"""Check a dispatched call against its method's contract.

``AGENTOS_RPC_CONTRACT`` selects the mode, read on every call:

* ``off`` (default, also any unknown value): nothing is checked.
* ``observe``: a mismatch is logged (``rpc.contract_mismatch``) with the
  method and the error locations, never the values, and the call is
  answered as usual.
* ``strict``: a mismatch fails the call with ``INTERNAL_ERROR`` and
  ``details.code == "CONTRACT_VIOLATION"``. The test suite runs in this mode.

The check never changes a call: the handler receives the raw params object
and its result is sent as returned, not re-serialised. A params mismatch
counts only when the handler accepted the call, so a spec can never be
stricter than its handler; when the handler fails, its own error stands.
"""

from __future__ import annotations

import os
from enum import StrEnum
from typing import Any

import structlog
from pydantic import ValidationError

from agentos.gateway.contract.spec import MethodSpec
from agentos.gateway.protocol import ErrorCode, ErrorDetailCode, ResFrame, make_error_res

log = structlog.get_logger(__name__)

CONTRACT_ENV = "AGENTOS_RPC_CONTRACT"
#: Error entries carried in one violation's ``details.errors``.
_MAX_ERRORS = 20


class ContractMode(StrEnum):
    OFF = "off"
    OBSERVE = "observe"
    STRICT = "strict"


def contract_mode() -> ContractMode:
    raw = os.environ.get(CONTRACT_ENV, "").strip().lower()
    try:
        return ContractMode(raw)
    except ValueError:
        return ContractMode.OFF


def _errors(exc: ValidationError, part: str) -> list[dict[str, str]]:
    # ``include_input=False``: params may carry secrets, and results private
    # data; a location and an error type say what is wrong without either.
    return [
        {
            "loc": ".".join([part, *(str(p) for p in item["loc"])]),
            "type": item["type"],
            "msg": item["msg"],
        }
        for item in exc.errors(include_url=False, include_input=False, include_context=False)
    ][:_MAX_ERRORS]


class CallCheck:
    """One call's check: params before the handler runs, result after."""

    def __init__(self, method: str, spec: MethodSpec, mode: ContractMode, params: Any) -> None:
        self.method = method
        self.spec = spec
        self.mode = mode
        # Validated before the handler runs: a handler may mutate its params.
        self.params_errors = self._validate("params", spec.params_adapter, params)

    def _validate(self, part: str, adapter: Any, value: Any) -> list[dict[str, str]]:
        if part == "params" and value is None:
            value = {}
        try:
            adapter.validate_python(value)
        except ValidationError as exc:
            return _errors(exc, part)
        except Exception as exc:  # noqa: BLE001 - a broken spec must not break the call
            return [{"loc": part, "type": "contract_error", "msg": type(exc).__name__}]
        return []

    def finish(self, req_id: str, result: Any) -> ResFrame | None:
        """The error to answer with instead of ``result``, or ``None``."""

        errors = self.params_errors + self._validate("result", self.spec.result_adapter, result)
        if not errors:
            return None
        if self.mode is ContractMode.OBSERVE:
            log.warning(
                "rpc.contract_mismatch",
                method=self.method,
                errors=[f"{e['loc']}:{e['type']}" for e in errors],
            )
            return None
        first = errors[0]
        return make_error_res(
            req_id,
            ErrorCode.INTERNAL_ERROR,
            f"{self.method}: {first['loc']} does not match the contract ({first['msg']})",
            details={
                "code": ErrorDetailCode.CONTRACT_VIOLATION.value,
                "method": self.method,
                "errors": errors,
            },
        )


def begin_check(method: str, spec: MethodSpec | None, params: Any) -> CallCheck | None:
    """Start checking a call, or ``None`` when there is nothing to check."""

    if spec is None:
        return None
    mode = contract_mode()
    if mode is ContractMode.OFF:
        return None
    return CallCheck(method, spec, mode, params)
