"""Check a dispatched call against its method's contract.

``AGENTOS_RPC_CONTRACT`` selects the mode, read on every call:

* ``off`` (default, also any unknown value): nothing is checked.
* ``observe``: a mismatch is logged (``rpc.contract_mismatch``) with the
  method and the error locations, never the values, and the call is
  answered as usual.
* ``strict``: a mismatch fails the call with ``INTERNAL_ERROR`` and
  ``details.code == "CONTRACT_VIOLATION"``. The test suite runs in this mode;
  it is meant for tests, not for a gateway in production (it also drops an
  event with an unregistered name, see :mod:`agentos.gateway.contract.events`).

The check never changes a call: the handler receives the raw params object
and its result is sent as returned, not re-serialised. A params mismatch
counts only when the handler accepted the call, so a spec can never be
stricter than its handler; when the handler fails, its own error stands.

A spec that cannot be checked (its validator fails to build, or the check
itself raises) is a ``contract_error`` like any other mismatch: logged in
``observe``, ``CONTRACT_VIOLATION`` in ``strict``. It never escapes dispatch,
and in ``off`` the spec is never touched.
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
    # Read on every call and every event frame: unset, the usual case, is one
    # env read and a comparison, never the enum's ValueError.
    raw = os.environ.get(CONTRACT_ENV, "")
    if not raw:
        return ContractMode.OFF
    raw = raw.strip().lower()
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


def _contract_error(part: str, exc: BaseException) -> dict[str, str]:
    # The exception's type only: its text may quote the value being checked.
    return {"loc": part, "type": "contract_error", "msg": type(exc).__name__}


class CallCheck:
    """One call's check: params before the handler runs, result after."""

    def __init__(self, method: str, spec: MethodSpec, mode: ContractMode, params: Any) -> None:
        self.method = method
        self.spec = spec
        self.mode = mode
        # Validated before the handler runs: a handler may mutate its params.
        self.params_errors = self._validate("params", params)

    def _validate(self, part: str, value: Any) -> list[dict[str, str]]:
        """The mismatches of ``value``; never raises (a broken spec is one)."""

        if part == "params" and value is None:
            value = {}
        try:
            # Read here, not by the caller: building the adapter can fail too.
            adapter = self.spec.params_adapter if part == "params" else self.spec.result_adapter
            adapter.validate_python(value)
            return []
        except ValidationError as exc:
            mismatch = exc
        except Exception as exc:  # noqa: BLE001 - a broken spec must not break the call
            return [_contract_error(part, exc)]
        try:
            return _errors(mismatch, part)
        except Exception as exc:  # noqa: BLE001 - same
            return [_contract_error(part, exc)]

    def finish(self, req_id: str, result: Any) -> ResFrame | None:
        """The error to answer with instead of ``result``, or ``None``.

        Never raises: the caller sends ``result`` when this returns ``None``.
        """

        try:
            errors = self.params_errors + self._validate("result", result)
            if not errors:
                return None
            if self.mode is ContractMode.OBSERVE:
                log.warning(
                    "rpc.contract_mismatch",
                    method=self.method,
                    errors=[f"{e['loc']}:{e['type']}" for e in errors],
                )
                return None
            return self._violation(req_id, errors)
        except Exception as exc:  # noqa: BLE001 - same
            if self.mode is ContractMode.OBSERVE:
                log.warning(
                    "rpc.contract_check_failed", method=self.method, error=type(exc).__name__
                )
                return None
            return self._violation(req_id, [_contract_error("result", exc)])

    def _violation(self, req_id: str, errors: list[dict[str, str]]) -> ResFrame:
        first = errors[0]
        if first["type"] == "contract_error":
            problem = f"the {first['loc']} contract cannot be checked"
        else:
            problem = f"{first['loc']} does not match the contract"
        message = f"{self.method}: {problem} ({first['msg']})"
        return make_error_res(
            req_id,
            ErrorCode.INTERNAL_ERROR,
            message,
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
    # Never raises: dispatch calls this outside its try, and the check only
    # runs ``_validate``, which turns any failure into a ``contract_error``.
    return CallCheck(method, spec, mode, params)
