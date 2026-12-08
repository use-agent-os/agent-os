"""The types a contract file declares: one :class:`MethodSpec` per RPC method."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any

from pydantic import BaseModel, ConfigDict, TypeAdapter


class WireModel(BaseModel):
    """Base of every params and result model.

    Unknown fields are always allowed, on params and on results alike: an
    older client sending a field the server dropped, or a server adding a
    field an older client ignores, must never fail a call.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class NoParams(WireModel):
    """Params of a method that reads none (any object is accepted)."""


@dataclass(frozen=True)
class MethodSpec:
    """The wire contract of one RPC method.

    ``params`` is a :class:`WireModel` checked against the raw params object
    (``None`` params are checked as ``{}``). ``result`` is any type pydantic
    can validate: a model, ``list[Model]``, ``Model | None``. ``since`` is the
    release that added the method, set only for methods added after the
    contract landed.
    """

    params: type[BaseModel]
    result: Any
    since: str | None = None

    @cached_property
    def params_adapter(self) -> TypeAdapter[Any]:
        return TypeAdapter(self.params)

    @cached_property
    def result_adapter(self) -> TypeAdapter[Any]:
        return TypeAdapter(self.result)


class ContractDriftError(RuntimeError):
    """A contract file disagrees with the registered RPC methods."""
