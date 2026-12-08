"""Gateway adapters for :class:`agentos.goals.GoalService`.

``agentos.goals`` takes every collaborator as a callable; this module builds
the real ones from the gateway's session manager, task runtime, event bridge,
channel manager and auxiliary-model client.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import structlog

from agentos import goals
from agentos.provider.auxiliary import get_auxiliary_client
from agentos.provider.types import ChatConfig, Message
from agentos.tools.authority import AUTHORITY_METADATA_KEY, authority_from_stored_metadata

log = structlog.get_logger(__name__)

JUDGE_TASK = "goal_judge"
JUDGE_MAX_TOKENS = 600


def build_goal_service(
    *,
    config: Any,
    storage: Any,
    session_manager: Any,
    task_runtime_ref: Callable[[], Any],
    event_emitter: Any,
    channel_manager_ref: Callable[[], Any],
) -> goals.GoalService:
    """Assemble the service the gateway registers with ``set_goal_service``."""
    from agentos.gateway.session_titler import fast_model_hint

    cfg = config.goals

    async def judge(goal: goals.Goal, transcript: str, session_key: str) -> str:
        hint = fast_model_hint(config, task=JUDGE_TASK)
        result = await get_auxiliary_client().complete(
            task=JUDGE_TASK,
            messages=[Message(role="user", content=goals.build_judge_prompt(goal, transcript))],
            preferred_provider=hint[0],
            preferred_model=hint[1],
            chat_config=ChatConfig(
                max_tokens=JUDGE_MAX_TOKENS,
                temperature=0.0,
                system=goals.JUDGE_SYSTEM_PROMPT,
            ),
            timeout=float(cfg.judge_timeout_seconds),
            session_key=session_key,
        )
        return str(result.text)

    async def send(
        session_key: str,
        text: str,
        provenance: dict[str, Any],
        key: str,
        authority: dict[str, Any] | None = None,
        follows: Any = None,
    ) -> Any:
        runtime = task_runtime_ref()
        if runtime is None:
            raise RuntimeError("task runtime is not ready")
        # What the turn follows from: the turn that just ended on the session
        # (its id), or the console route ``/goal`` was typed on. The runtime
        # builds the turn from it only when it is yours at the console.
        standing: dict[str, Any] = {}
        if isinstance(follows, str):
            standing["owner_turn_id"] = follows
        elif follows is not None:
            standing["console_route"] = follows
        # The ceiling stored with the goal (stored route-metadata form), if the
        # turn that set it ran on someone else's behalf.
        ceiling = (
            authority_from_stored_metadata({AUTHORITY_METADATA_KEY: authority})
            if authority
            else None
        )
        return await runtime.send(
            session_key, text, provenance, idempotency_key=key, authority=ceiling, **standing
        )

    async def read_transcript(session_key: str, n: int) -> list[dict[str, Any]]:
        return list(await session_manager.read_recent_transcript(session_key, n))

    async def session_tokens(session_key: str) -> int | None:
        node = await session_manager.get_session(session_key)
        total = getattr(node, "total_tokens", None)
        return int(total) if isinstance(total, int | float) else None

    def has_other_work(session_key: str) -> bool:
        runtime = task_runtime_ref()
        return bool(runtime is not None and runtime.active_task_ids(session_key))

    async def notify(session_key: str, text: str, goal: goals.Goal) -> None:
        await session_manager.append_message(
            session_key,
            role="system",
            content=text,
            provenance=dict(goals.CONTINUATION_PROVENANCE),
        )
        await event_emitter(
            session_key,
            "session.event.goal",
            {"session_key": session_key, "message": text, "goal": goal.to_public()},
        )
        await _deliver_to_channel(session_manager, channel_manager_ref(), session_key, text)

    return goals.GoalService(
        storage,
        judge=judge,
        send=send,
        notify=notify,
        read_transcript=read_transcript,
        session_tokens=session_tokens,
        has_other_work=has_other_work,
        resume_after_restart=bool(cfg.resume_after_restart),
        default_max_turns=int(cfg.default_max_turns),
    )


async def _deliver_to_channel(
    session_manager: Any, channel_manager: Any, session_key: str, text: str
) -> None:
    """Send *text* where the session's last channel message came from, if any."""
    if channel_manager is None:
        return
    from agentos.gateway.background_completion import (
        _build_channel_message,
        _delivery_target_from_session,
    )

    target = await _delivery_target_from_session(session_manager, session_key)
    if target is None:
        return
    adapter = channel_manager.get(target.channel_name)
    if adapter is None:
        return
    try:
        await adapter.send(
            _build_channel_message(
                channel_name=target.channel_name,
                channel_id=target.channel_id,
                thread_id=target.thread_id,
                content=text,
            )
        )
    except Exception:
        log.warning("goal.channel_delivery_failed", session_key=session_key, exc_info=True)


__all__ = ["build_goal_service"]
