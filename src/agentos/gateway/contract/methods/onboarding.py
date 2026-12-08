"""Contract of the methods ``agentos.gateway.rpc_onboarding`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec

SPECS: dict[str, MethodSpec] = {}

PENDING: frozenset[str] = frozenset(
    {
        "auth.status",
        "auth.xai.login.poll",
        "auth.xai.login.start",
        "auth.xai.logout",
        "onboarding.audio.configure",
        "onboarding.catalog",
        "onboarding.channel.disable",
        "onboarding.channel.enable",
        "onboarding.channel.probe",
        "onboarding.channel.remove",
        "onboarding.channel.upsert",
        "onboarding.imageGeneration.configure",
        "onboarding.memory_embedding.configure",
        "onboarding.provider.configure",
        "onboarding.router.configure",
        "onboarding.search.configure",
        "onboarding.status",
        "onboarding.x_search.configure",
    }
)
