"""Contract of the methods ``agentos.gateway.rpc_models`` registers."""

from __future__ import annotations

from agentos.gateway.contract.spec import MethodSpec, WireModel


class ModelsListParams(WireModel):
    #: Only this provider's models; the active provider's when absent.
    provider: str | None = None
    #: Only models having every one of these (``tools``, ``vision``, ...).
    capabilities: list[str] | None = None


class ModelPricing(WireModel):
    inputPer1k: float  # noqa: N815 - wire name
    outputPer1k: float  # noqa: N815 - wire name


class ModelInfo(WireModel):
    id: str
    name: str
    provider: str
    contextWindow: int  # noqa: N815 - wire name
    #: Always holds ``chat``; ``tools``, ``vision``, ``reasoning`` when supported.
    capabilities: list[str]
    pricing: ModelPricing


SPECS: dict[str, MethodSpec] = {
    "models.list": MethodSpec(params=ModelsListParams, result=list[ModelInfo]),
}

PENDING: frozenset[str] = frozenset()
