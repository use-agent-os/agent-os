"""Boot warms the price cache for every model the gateway prices on a turn.

The preload used to run only for ``llm.provider == "openrouter"`` with a key,
so every other provider paid for the price fetches on its first turn (#4158).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway.boot import _pricing_preload_models


def _config(*, provider: str, model: str | None, tiers: Any, base_url: str = "") -> Any:
    return SimpleNamespace(
        llm=SimpleNamespace(provider=provider, model=model, base_url=base_url),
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
    ]


def test_preload_sends_no_locally_served_model_ids() -> None:
    """Boot must not tell a public pricing catalog which local models exist."""
    config = _config(
        provider="ollama",
        model="qwen3:8b",
        tiers={
            "c0": {"model": "meta-llama/Llama-3.1-8B-Instruct"},
            "c1": {"provider": "vllm", "model": "mistralai/Mistral-7B-Instruct"},
            "c2": {"provider": "openrouter", "model": "z-ai/glm-5.2"},
        },
    )

    assert _pricing_preload_models(config) == [("z-ai/glm-5.2", "openrouter")]


@pytest.mark.parametrize(
    "base_url",
    [
        "http://localhost:8000/v1",
        "http://127.0.0.1:1234/v1",
        "http://192.168.1.20:8000/v1",
        "http://gpu-box.local:8000/v1",
        "http://[::1]:8000/v1",
    ],
)
def test_preload_skips_the_gateway_provider_behind_a_private_base_url(base_url: str) -> None:
    config = _config(
        provider="openai",
        model="meta-llama/Llama-3.1-8B-Instruct",
        base_url=base_url,
        tiers={
            "c0": {"model": "meta-llama/Llama-3.1-8B-Instruct"},
            "c1": {"provider": "openai", "model": "qwen/qwen3-32b"},
            "c2": {"provider": "openrouter", "model": "z-ai/glm-5.2"},
        },
    )

    assert _pricing_preload_models(config) == [("z-ai/glm-5.2", "openrouter")]


@pytest.mark.parametrize(
    "base_url",
    [
        "http://vllm:8000/v1",
        "http://host.docker.internal:11434/v1",
        "http://llm.corp.internal/v1",
        "http://gpu-box.lan:8000/v1",
        "http://gpu-box.home.arpa:8000/v1",
        "http://gpu-box.tail1234.ts.net:8000/v1",
        "http://100.101.102.103:8000/v1",
        "http://[fe80::1%25eth0]:8000/v1",
    ],
)
def test_preload_skips_self_hosted_names_and_tailnet_addresses(base_url: str) -> None:
    """Docker, LAN and Tailscale hosts are private too, judged without DNS."""
    config = _config(
        provider="openai",
        model="meta-llama/Llama-3.1-8B-Instruct",
        base_url=base_url,
        tiers={"c0": {"provider": "openrouter", "model": "z-ai/glm-5.2"}},
    )

    assert _pricing_preload_models(config) == [("z-ai/glm-5.2", "openrouter")]


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.openai.com/v1",
        "http://[2001:4860:4860::8888]/v1",
        "http://8.8.8.8/v1",
        "http://100.128.0.1/v1",
    ],
)
def test_preload_keeps_the_gateway_provider_behind_a_public_base_url(base_url: str) -> None:
    config = _config(
        provider="openai",
        model="gpt-5.5",
        base_url=base_url,
        tiers={},
    )

    assert _pricing_preload_models(config) == [("gpt-5.5", "openai")]


def test_preload_tolerates_a_missing_router_and_model() -> None:
    config = SimpleNamespace(llm=SimpleNamespace(provider="ollama", model=None))

    assert _pricing_preload_models(config) == []
