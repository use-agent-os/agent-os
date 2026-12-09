"""The wire contract of the gateway's RPC methods.

A side table beside the RPC registry: ``contract/methods/<module>.py`` holds
the params and result models of the methods one handler module registers.
Handler modules are not edited. The table is joined to the registry when the
registry is locked (:func:`agentos.gateway.rpc.registry.validate_classification`)
and checked on dispatch as ``AGENTOS_RPC_CONTRACT`` says (see
:mod:`agentos.gateway.contract.enforce`). ``scripts/protocol_schema.py``
exports the table as JSON Schema under ``contract/schema/``.

The names of the events the gateway sends live in
:mod:`agentos.gateway.contract.events`, checked on every sent event under the
same mode and exported beside the schemas.
"""

from __future__ import annotations

from agentos.gateway.contract.enforce import (
    CONTRACT_ENV,
    CallCheck,
    ContractMode,
    begin_check,
    contract_mode,
)
from agentos.gateway.contract.events import (
    FAMILIES,
    FIXED_EVENTS,
    EventFamily,
    UnregisteredEventError,
    check_event,
    event_names,
    fan_out_allowed,
    take_rejected,
)
from agentos.gateway.contract.spec import ContractDriftError, MethodSpec, NoParams, WireModel
from agentos.gateway.contract.table import (
    ContractFile,
    ContractTable,
    contract_module_for,
    load_table,
    validate_table,
)

__all__ = [
    "CONTRACT_ENV",
    "FAMILIES",
    "FIXED_EVENTS",
    "CallCheck",
    "ContractDriftError",
    "ContractFile",
    "ContractMode",
    "ContractTable",
    "EventFamily",
    "MethodSpec",
    "NoParams",
    "UnregisteredEventError",
    "WireModel",
    "begin_check",
    "check_event",
    "contract_mode",
    "contract_module_for",
    "event_names",
    "fan_out_allowed",
    "take_rejected",
    "load_table",
    "validate_table",
]
