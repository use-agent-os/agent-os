"""Shared onboarding/configuration core used by CLI, RPC, and WebUI."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agentos.onboarding.audio_specs import (
        AudioProviderSetupField,
        AudioProviderSetupSpec,
        audio_provider_catalog_payload,
        get_audio_provider_setup_spec,
        list_audio_provider_setup_specs,
    )
    from agentos.onboarding.channel_specs import (
        ChannelSetupField,
        ChannelSetupSpec,
        channel_catalog_payload,
        get_channel_setup_spec,
        list_channel_setup_specs,
    )
    from agentos.onboarding.image_generation_specs import (
        ImageGenerationProviderSetupField,
        ImageGenerationProviderSetupSpec,
        get_image_generation_provider_setup_spec,
        image_generation_provider_catalog_payload,
        list_image_generation_provider_setup_specs,
    )
    from agentos.onboarding.memory_embedding_specs import (
        MemoryEmbeddingProviderSetupSpec,
        get_memory_embedding_provider_setup_spec,
        list_memory_embedding_provider_setup_specs,
        memory_embedding_provider_catalog_payload,
    )
    from agentos.onboarding.provider_specs import (
        ProviderSetupField,
        ProviderSetupSpec,
        get_provider_setup_spec,
        list_provider_setup_specs,
        provider_catalog_payload,
    )
    from agentos.onboarding.router_specs import (
        RouterSetupProfile,
        get_router_setup_profile,
        list_router_setup_profiles,
        router_catalog_payload,
    )
    from agentos.onboarding.search_specs import (
        SearchProviderSetupField,
        SearchProviderSetupSpec,
        get_search_provider_setup_spec,
        list_search_provider_setup_specs,
        search_provider_catalog_payload,
    )

# Public name -> defining submodule, resolved on first access (PEP 562), so
# importing one leaf such as `onboarding.config_store` does not load every
# setup-spec module (and, through `provider_specs`, the gateway config).
_LAZY_EXPORTS: dict[str, str] = {
    "AudioProviderSetupField": "agentos.onboarding.audio_specs",
    "AudioProviderSetupSpec": "agentos.onboarding.audio_specs",
    "audio_provider_catalog_payload": "agentos.onboarding.audio_specs",
    "get_audio_provider_setup_spec": "agentos.onboarding.audio_specs",
    "list_audio_provider_setup_specs": "agentos.onboarding.audio_specs",
    "ChannelSetupField": "agentos.onboarding.channel_specs",
    "ChannelSetupSpec": "agentos.onboarding.channel_specs",
    "channel_catalog_payload": "agentos.onboarding.channel_specs",
    "get_channel_setup_spec": "agentos.onboarding.channel_specs",
    "list_channel_setup_specs": "agentos.onboarding.channel_specs",
    "ImageGenerationProviderSetupField": "agentos.onboarding.image_generation_specs",
    "ImageGenerationProviderSetupSpec": "agentos.onboarding.image_generation_specs",
    "get_image_generation_provider_setup_spec": "agentos.onboarding.image_generation_specs",
    "image_generation_provider_catalog_payload": "agentos.onboarding.image_generation_specs",
    "list_image_generation_provider_setup_specs": "agentos.onboarding.image_generation_specs",
    "MemoryEmbeddingProviderSetupSpec": "agentos.onboarding.memory_embedding_specs",
    "get_memory_embedding_provider_setup_spec": "agentos.onboarding.memory_embedding_specs",
    "list_memory_embedding_provider_setup_specs": "agentos.onboarding.memory_embedding_specs",
    "memory_embedding_provider_catalog_payload": "agentos.onboarding.memory_embedding_specs",
    "ProviderSetupField": "agentos.onboarding.provider_specs",
    "ProviderSetupSpec": "agentos.onboarding.provider_specs",
    "get_provider_setup_spec": "agentos.onboarding.provider_specs",
    "list_provider_setup_specs": "agentos.onboarding.provider_specs",
    "provider_catalog_payload": "agentos.onboarding.provider_specs",
    "RouterSetupProfile": "agentos.onboarding.router_specs",
    "get_router_setup_profile": "agentos.onboarding.router_specs",
    "list_router_setup_profiles": "agentos.onboarding.router_specs",
    "router_catalog_payload": "agentos.onboarding.router_specs",
    "SearchProviderSetupField": "agentos.onboarding.search_specs",
    "SearchProviderSetupSpec": "agentos.onboarding.search_specs",
    "get_search_provider_setup_spec": "agentos.onboarding.search_specs",
    "list_search_provider_setup_specs": "agentos.onboarding.search_specs",
    "search_provider_catalog_payload": "agentos.onboarding.search_specs",
}


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module_path), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    "AudioProviderSetupField",
    "AudioProviderSetupSpec",
    "ChannelSetupField",
    "ChannelSetupSpec",
    "ImageGenerationProviderSetupField",
    "ImageGenerationProviderSetupSpec",
    "MemoryEmbeddingProviderSetupSpec",
    "ProviderSetupField",
    "ProviderSetupSpec",
    "RouterSetupProfile",
    "SearchProviderSetupField",
    "SearchProviderSetupSpec",
    "audio_provider_catalog_payload",
    "channel_catalog_payload",
    "get_audio_provider_setup_spec",
    "get_channel_setup_spec",
    "get_image_generation_provider_setup_spec",
    "get_memory_embedding_provider_setup_spec",
    "get_provider_setup_spec",
    "get_router_setup_profile",
    "get_search_provider_setup_spec",
    "image_generation_provider_catalog_payload",
    "memory_embedding_provider_catalog_payload",
    "list_audio_provider_setup_specs",
    "list_channel_setup_specs",
    "list_image_generation_provider_setup_specs",
    "list_memory_embedding_provider_setup_specs",
    "list_provider_setup_specs",
    "list_router_setup_profiles",
    "list_search_provider_setup_specs",
    "provider_catalog_payload",
    "router_catalog_payload",
    "search_provider_catalog_payload",
]
