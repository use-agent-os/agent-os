"""Shared enqueue helper for turn ingress."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from agentos.observability.decision_log import PipelineStepRecord

if TYPE_CHECKING:
    # Type-check only: runtime import would cycle through agentos.tools.
    from agentos.gateway.routing import RouteEnvelope
    from agentos.gateway.task_runtime import TaskHandle, TaskRuntime
    from agentos.tools.types import ClientTools


def _ingress_step_record() -> PipelineStepRecord:
    """The single ``PipelineStepRecord`` the helper records per call."""
    return PipelineStepRecord(
        step_name="start_turn_via_runtime",
        applied=True,
        routing_source="none",
    )


async def start_turn_via_runtime(
    runtime: TaskRuntime,
    envelope: RouteEnvelope,
    message: str,
    *,
    attachments: list[dict[str, Any]] | None = None,
    mode: str | None = None,
    run_kind: str = "default",
    no_memory_capture: bool = False,
    semantic_message: str | None = None,
    persisted_user_message_id: str | None = None,
    fresh_user_session: bool | None = None,
    stream_event_sink: Callable[[Any], Awaitable[None]] | None = None,
    idempotency_key: str | None = None,
    idempotency_fingerprint: str | None = None,
    deferred_input: Callable[[], Awaitable[tuple[str, str | None]]] | None = None,
    model_override: str | None = None,
    client_tools: ClientTools | None = None,
) -> TaskHandle:
    """Enqueue a turn. Exceptions propagate — recovery is surface-specific.

    For DecisionLog ownership: the helper passes a
    ``PipelineStepRecord`` to ``TaskRuntime.enqueue`` via the
    ``ingress_pipeline_steps`` kwarg. The runtime stores it on ``TaskRun``
    (not on ``envelope.metadata``) so the cached envelope in
    ``_last_envelope_by_session`` cannot leak stale ingress markers into
    later proactive sends via ``TaskRuntime.send``.

    ``semantic_message`` is the raw user text used by semantic runtime
    processing when the runtime path needs to diverge from the persisted
    ``message`` (for example, transcript stamping after persistence).
    Forwarded only when set so legacy callers and mocks pre-dating the kwarg work.

    ``no_memory_capture`` is forwarded only when truthy for the same
    legacy-compatibility reason, as is ``deferred_input`` (a ``steer``
    message whose user row is written when a running turn takes it) and
    ``model_override`` (the provider model for this turn alone).
    """
    kwargs: dict[str, Any] = {
        "attachments": attachments,
        "mode": mode,
        "run_kind": run_kind,
        "ingress_pipeline_steps": (_ingress_step_record(),),
    }
    if no_memory_capture:
        kwargs["no_memory_capture"] = True
    if semantic_message is not None:
        kwargs["semantic_message"] = semantic_message
    if persisted_user_message_id is not None:
        kwargs["persisted_user_message_id"] = persisted_user_message_id
    if fresh_user_session is not None:
        kwargs["fresh_user_session"] = fresh_user_session
    if stream_event_sink is not None:
        kwargs["stream_event_sink"] = stream_event_sink
    if idempotency_key:
        # Recorded on the task so a retry after a gateway restart finds it.
        kwargs["idempotency_key"] = idempotency_key
        if idempotency_fingerprint:
            kwargs["idempotency_fingerprint"] = idempotency_fingerprint
    if deferred_input is not None:
        kwargs["deferred_input"] = deferred_input
    if model_override:
        kwargs["model_override"] = model_override
    if client_tools is not None:
        kwargs["client_tools"] = client_tools
    return await runtime.enqueue(envelope, message, **kwargs)
