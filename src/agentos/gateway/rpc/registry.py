"""RPC method registry with connection-surface authorization."""

from __future__ import annotations

import time
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from agentos.engine.runtime import TurnRunner

from agentos import __version__
from agentos.gateway.access import (
    CHANNEL_RPC_METHODS,
    CONTROL_AND_CHANNEL,
    CONTROL_ONLY,
    ENROLL_RPC_METHODS,
    NODE_RPC_METHODS,
    ConnectionSurface,
    normalize_audiences,
)
from agentos.gateway.auth import AccessContext
from agentos.gateway.contract import MethodSpec, begin_check
from agentos.gateway.protocol import (
    ERROR_METHOD_NOT_FOUND,
    ERROR_UNAUTHORIZED,
    ERROR_UNAVAILABLE,
    ResFrame,
    make_error_res,
    make_ok_res,
)
from agentos.gateway.rpc.device_classes import (
    DEVICE_VIAS,
    device_method_class,
    device_refusal,
    validate_device_classes,
)
from agentos.gateway.session_services import get_session_storage

# Handler type: (params, context) -> payload or raises
RpcHandlerFn = Callable[[Any, "RpcContext"], Coroutine[Any, Any, Any]]

log = structlog.get_logger(__name__)


@dataclass
class RpcContext:
    """Per-request execution context passed to RPC handlers."""

    conn_id: str
    # Test-friendly default. Production call sites always pass an access
    # context explicitly.
    access: AccessContext = field(
        default_factory=lambda: AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=False,
        )
    )
    session_manager: Any = None
    config: Any = None
    start_time_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    provider_selector: Any = None  # ModelSelector instance (injected at boot)
    tool_registry: Any = None  # ToolRegistry instance (injected at boot)
    subscription_manager: Any = None  # SubscriptionManager for session-scoped events
    channel_manager: Any = None  # ChannelManager | None (injected at boot)
    usage_tracker: Any = None  # UsageTracker instance (injected at boot)
    skill_loader: Any = None  # SkillLoader instance (injected at boot)
    cron_scheduler: Any = None  # SchedulerEngine instance (injected at boot)
    turn_runner: TurnRunner | None = None  # TurnRunner instance (injected at boot)
    task_runtime: Any = None  # TaskRuntime instance (injected at boot)
    heartbeat_service: Any = None  # Task-style heartbeat service (injected at boot)
    heartbeat_loop: Any = None  # Background heartbeat loop (injected at boot)
    agent_registry: Any = None  # AgentRegistry instance (injected at boot)
    diagnostics_state: Any = None  # DiagnosticsState instance (injected at boot)
    memory_managers: dict[str, Any] = field(default_factory=dict)
    memory_stores: dict[str, Any] = field(default_factory=dict)
    memory_retrievers: dict[str, Any] = field(default_factory=dict)
    originating_envelope: Any = None  # Channel RouteEnvelope for RPC side effects
    model_catalog: Any = None  # Boot-fetched ModelCatalog instance
    #: Gives the calling connection operator standing for the rest of its life
    #: (``operator.unlock.redeem``). ``None`` where there is no live connection.
    grant_operator: Callable[[], None] | None = None
    #: The signed request this call arrived as, once its signature was checked
    #: (``gateway.signed_requests.SignedRequest``). ``None`` for a plain call.
    #: Set by the dispatcher, never by a caller.
    signed: Any = None


@dataclass
class RpcMethodEntry:
    name: str
    handler: RpcHandlerFn
    audiences: frozenset[ConnectionSurface]


def require_params_dict(params: Any) -> dict[str, Any]:
    """Return ``params`` as a mapping, or raise ``ValueError``.

    Handlers used to narrow ``params: dict | None`` with
    ``assert isinstance(params, dict)``. ``python -O`` and ``PYTHONOPTIMIZE``
    strip assertions, so under an optimized interpreter that narrowing is a
    comment: a non-mapping payload reaches the subscripts below it and leaves
    the handler as an unhandled ``TypeError`` — reported as ``INTERNAL_ERROR``
    rather than the ``INVALID_REQUEST`` the protocol promises for a malformed
    request. A plain ``raise`` holds in every interpreter mode, and
    :meth:`RpcRegistry.dispatch` already maps ``ValueError`` to
    ``INVALID_REQUEST``.
    """
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    return params


class RpcUnavailableError(RuntimeError):
    """Raised when a method exists but its backing capability is not wired."""


class RpcHandlerError(Exception):
    """Structured error a handler can raise to carry a code + details payload.

    The dispatcher converts this into a ``ResFrame`` with
    :class:`ErrorShape` populated from the exception's ``code``, ``message``,
    and ``details`` attributes. Handlers use it when a raw exception would
    lose context the client needs — e.g. ``sessions.reset`` returning a
    :class:`FlushReceipt` alongside the error so the UI can render the
    failure mode.
    """

    def __init__(
        self, code: str, message: str, *, details: Any | None = None, retryable: bool = False
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        self.retryable = retryable


class AudienceDriftError(RuntimeError):
    """Raised when an RPC registration violates a surface invariant."""


class RpcRegistry:
    """Canonical registry + dispatcher for gateway RPC method names.

    Thin adapter over the historical ``RpcDispatcher`` shape — the two names
    are aliased in the module's public export (:data:`RpcDispatcher`) so that
    every caller written against the old class keeps working verbatim.

    The method surface is intentionally tiny and stable:

    * :meth:`register` / :meth:`method` add a handler. The fail-closed default
      is the Control surface.
    * :meth:`unregister` removes one.
    * :meth:`methods` / :meth:`list_methods` enumerate registered names.
    * :meth:`dispatch` routes requests only when their admitted surface is an
      explicit audience.
    """

    def __init__(self) -> None:
        self._methods: dict[str, RpcMethodEntry] = {}
        self._locked = False
        #: Method name → wire contract, joined when the registry is locked.
        #: Empty for a registry nobody joined (the checks never run).
        self._contract: Mapping[str, MethodSpec] = {}

    def register(
        self,
        name: str,
        handler: RpcHandlerFn,
        audiences: ConnectionSurface | frozenset[ConnectionSurface] = CONTROL_ONLY,
    ) -> None:
        """Register ``handler`` for ``name``.

        The process-wide registry is locked after boot-time validation so
        retained/deprecated modules cannot register handlers through a late
        import.
        """
        if self._locked:
            raise AudienceDriftError(
                f"RPC registry is locked; refusing late registration for {name!r}"
            )
        self._methods[name] = RpcMethodEntry(
            name=name,
            handler=handler,
            audiences=normalize_audiences(audiences),
        )

    def lock_registration(self) -> None:
        """Prevent additional methods from being registered after boot."""
        self._locked = True

    def join_contract(self, specs: Mapping[str, MethodSpec]) -> None:
        """Check calls to these methods against their specs on dispatch.

        Whether a call is checked, and what a mismatch does, is
        ``AGENTOS_RPC_CONTRACT`` (:mod:`agentos.gateway.contract.enforce`).
        """
        self._contract = dict(specs)

    def method(
        self,
        name: str,
        audiences: ConnectionSurface | frozenset[ConnectionSurface] = CONTROL_ONLY,
    ) -> Callable:
        """Decorator form of :meth:`register`."""

        def decorator(fn: RpcHandlerFn) -> RpcHandlerFn:
            self.register(name, fn, audiences)
            return fn

        return decorator

    def unregister(self, name: str) -> bool:
        """Remove a method by name. Returns True if it existed."""
        return self._methods.pop(name, None) is not None

    def methods(self) -> list[str]:
        """Return the list of registered method names (sorted, stable)."""
        return sorted(self._methods.keys())

    # Backwards-compatible alias retained for call-sites that still use the
    # older name. New code should prefer :meth:`methods`.
    def list_methods(self) -> list[str]:
        return self.methods()

    def get_entry(self, name: str) -> RpcMethodEntry | None:
        """Return the registered entry for ``name`` or None."""
        return self._methods.get(name)

    async def dispatch(self, req_id: str, method: str, params: Any, ctx: RpcContext) -> ResFrame:
        entry = self._methods.get(method)
        if entry is None:
            return make_error_res(req_id, ERROR_METHOD_NOT_FOUND, f"Method not found: {method}")

        if not ctx.access.admitted or ctx.access.surface not in entry.audiences:
            return make_error_res(
                req_id,
                ERROR_UNAUTHORIZED,
                f"Method {method} is unavailable on the {ctx.access.surface.value} surface",
            )

        refusal = device_refusal(method, ctx.access.operator_via)
        if refusal is not None:
            return make_error_res(
                req_id, ERROR_UNAUTHORIZED, refusal, details={"code": "DEVICE_METHOD_REFUSED"}
            )

        # A connection a paired device proved is the device's only while the
        # device stands: revoked, or its registry found tampered after it
        # connected (a provisional one, at the first check after an unlock),
        # and it is nobody. Asked here, on every call, before any signature
        # is read, so a connection opened before is held to what the registry
        # knows now.
        if ctx.access.operator_via in DEVICE_VIAS or ctx.access.device_id is not None:
            from agentos.gateway.devices import get_device_registry

            if get_device_registry().standing(ctx.access.device_id) is None:
                from agentos.gateway.websocket import settle_devices

                # Whatever made it stop standing ends the device's other
                # connections now, not at their next call (without waiting
                # on any of them).
                try:
                    settle_devices()
                except Exception:  # noqa: BLE001 - the refusal below stands either way
                    log.warning("rpc.settle_devices_failed", exc_info=True)
                return make_error_res(req_id, "device.revoked", "This device is no longer paired.")

        # A paired device signs the requests that release money or a key
        # (the ``signed`` class), and may sign any other. The signature is
        # checked here, in one place, before any handler sees the params;
        # the handler then gets the very text that was signed, parsed.
        ctx = replace(ctx, signed=None) if ctx.signed is not None else ctx
        via = ctx.access.operator_via
        if device_method_class(method, via) is not None:
            from agentos.gateway import signed_requests as signing
            from agentos.gateway.devices import get_device_registry, relying_party

            needs_signature = device_method_class(method, via) == "signed"
            if needs_signature or signing.is_signed_envelope(params):
                try:
                    signed = signing.verify_signed_request(
                        get_device_registry(),
                        signing.get_challenge_store(),
                        device_id=ctx.access.device_id,
                        method=method,
                        params=params,
                        rp=relying_party(ctx.config) if via == "device_session" else None,
                    )
                except signing.SignedRequestError as exc:
                    return make_error_res(req_id, exc.code, exc.message)
                except Exception:  # noqa: BLE001 - a request that cannot be checked is not signed
                    log.warning("rpc.signed_request_check_failed", method=method, exc_info=True)
                    return make_error_res(
                        req_id, "device.signature_invalid", "The signed request could not be read."
                    )
                try:
                    signing.record_signed_request(signed)
                except Exception:  # noqa: BLE001 - no audit row, no action
                    return make_error_res(
                        req_id,
                        ERROR_UNAVAILABLE,
                        "The signed request could not be recorded, so it was not carried out.",
                        retryable=True,
                    )
                params = signed.params
                ctx = replace(ctx, signed=signed)

        check = begin_check(method, self._contract.get(method), params)
        try:
            result = await entry.handler(params, ctx)
            violation = check.finish(req_id, result) if check is not None else None
            if violation is not None:
                return violation
            return make_ok_res(req_id, result)
        except RpcHandlerError as exc:
            return make_error_res(
                req_id, exc.code, exc.message, retryable=exc.retryable, details=exc.details
            )
        except RpcUnavailableError as exc:
            return make_error_res(req_id, ERROR_UNAVAILABLE, str(exc), retryable=True)
        except ValueError as exc:
            return make_error_res(req_id, "INVALID_REQUEST", str(exc))
        except KeyError as exc:
            return make_error_res(req_id, "NOT_FOUND", str(exc))
        except Exception as exc:
            from agentos.redact import redact_sensitive_text

            return make_error_res(
                req_id, "INTERNAL_ERROR", redact_sensitive_text(str(exc)) or str(exc)
            )


# Backwards-compatible alias: the historical class name remains importable.
RpcDispatcher = RpcRegistry


# ---------------------------------------------------------------------------
# Module-level singleton + built-in handlers
# ---------------------------------------------------------------------------

_registry = RpcRegistry()


async def _health(params: Any, ctx: RpcContext) -> dict[str, Any]:
    return {"status": "ok", "uptime_ms": int(time.time() * 1000) - ctx.start_time_ms}


async def _status(params: Any, ctx: RpcContext) -> dict[str, Any]:
    from agentos.gateway.boot import _boot_time_ms

    now = int(time.time() * 1000)
    uptime = now - _boot_time_ms if _boot_time_ms > 0 else 0

    provider_name = None
    if ctx.provider_selector is not None:
        # Configured provider id (e.g. "openrouter"), not the OpenAI-compatible
        # backend class physically serving it. See app.api_system_status.
        provider_name = getattr(ctx.provider_selector, "active_provider_id", None)
        if not provider_name:
            try:
                p = ctx.provider_selector.resolve()
                provider_name = getattr(p, "provider_name", None)
            except Exception:
                pass

    active_sessions = 0
    from agentos.gateway.session_read_access import agent_visible_sessions

    visible = await agent_visible_sessions(ctx)
    if visible is not None:
        # An agent's connection counts the sessions it may read, as its lists do.
        active_sessions = len(visible)
    elif ctx.session_manager is not None:
        storage = get_session_storage(ctx.session_manager)
        if storage is not None:
            try:
                sessions = await storage.list_sessions(limit=1000)
                active_sessions = len(sessions)
            except Exception:
                pass

    return {
        "status": "running",
        "version": __version__,
        "uptime_ms": uptime,
        "provider": provider_name,
        "active_sessions": active_sessions,
    }


async def _config_get(params: Any, ctx: RpcContext) -> Any:
    if ctx.config is None:
        return {}
    cfg_dict = (
        ctx.config.to_public_dict()
        if hasattr(ctx.config, "to_public_dict")
        else ctx.config.model_dump()
        if hasattr(ctx.config, "model_dump")
        else {}
    )
    if isinstance(params, dict):
        path = params.get("path")
        if path:
            parts = path.split(".")
            val: Any = cfg_dict
            for part in parts:
                if isinstance(val, dict):
                    val = val.get(part)
                else:
                    val = None
                    break
            return val
    return cfg_dict


async def _sessions_get(params: Any, ctx: RpcContext) -> dict[str, Any]:
    if ctx.session_manager is None:
        raise RpcUnavailableError("No session manager available")
    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        raise RpcUnavailableError("No session storage available")
    if not isinstance(params, dict) or "key" not in params:
        raise ValueError("params.key is required")
    from agentos.gateway.session_read_access import authorize_session_access

    await authorize_session_access(ctx, str(params["key"]))
    session = await storage.get_session(params["key"])
    if session is None:
        raise KeyError(f"Session not found: {params['key']}")
    return {
        "session_key": session.session_key,
        "session_id": session.session_id,
        "status": session.status,
        "agent_id": session.agent_id,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
    }


async def _gateway_identity_get(params: Any, ctx: RpcContext) -> dict[str, Any]:
    import socket

    return {"machine_name": socket.gethostname(), "version": __version__, "conn_id": ctx.conn_id}


async def _last_heartbeat(params: Any, ctx: RpcContext) -> dict[str, Any]:
    heartbeat_service = getattr(ctx, "heartbeat_service", None)
    if heartbeat_service is not None:
        status = getattr(heartbeat_service, "last_run_status", None)
        if status:
            return dict(status)
    return {"ts": int(time.time() * 1000)}


# Register all built-in methods against the singleton.
_registry.register("health", _health)
_registry.register("status", _status, CONTROL_AND_CHANNEL)
_registry.register("config.get", _config_get)
_registry.register("sessions.get", _sessions_get)
_registry.register("gateway.identity.get", _gateway_identity_get)
_registry.register("last-heartbeat", _last_heartbeat)


def get_registry() -> RpcRegistry:
    """Return the process-wide :class:`RpcRegistry` singleton."""

    return _registry


def get_dispatcher() -> RpcRegistry:
    """Backwards-compatible alias for :func:`get_registry`.

    Handler modules register through this one. Callers that dispatch use
    ``agentos.gateway.rpc.get_dispatcher``, which first imports every handler
    module and locks the registry.
    """

    return _registry


def validate_classification(registry: RpcRegistry | None = None) -> None:
    """Audit the small non-Control RPC surface and lock registrations.

    For the process-wide registry, also check the device-class table and the
    wire contract (``agentos.gateway.contract``) against the registered
    methods, and join the contract so dispatch can check calls against it.
    """

    target = registry if registry is not None else _registry
    for name in target.methods():
        entry = target.get_entry(name)
        if entry is None:
            continue
        has_channel = ConnectionSurface.CHANNEL in entry.audiences
        has_node = ConnectionSurface.NODE in entry.audiences
        if has_channel != (name in CHANNEL_RPC_METHODS):
            raise AudienceDriftError(
                f"{name!r} channel audience disagrees with CHANNEL_RPC_METHODS"
            )
        if has_node != (name in NODE_RPC_METHODS):
            raise AudienceDriftError(f"{name!r} node audience disagrees with NODE_RPC_METHODS")
        has_enroll = ConnectionSurface.ENROLL in entry.audiences
        if has_enroll != (name in ENROLL_RPC_METHODS):
            raise AudienceDriftError(f"{name!r} enroll audience disagrees with ENROLL_RPC_METHODS")
    if registry is None:
        validate_device_classes(target.methods())
        from agentos.gateway.contract import load_table, validate_table

        contract = load_table()
        validate_table(contract, target.methods())
        target.join_contract(contract.specs)
        target.lock_registration()
