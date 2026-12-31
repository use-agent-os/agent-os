from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Coroutine
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.engine.pipeline import TurnContext
from agentos.engine.router_step_runner import RouterStepRunner
from agentos.engine.runtime import TurnRunner
from agentos.engine.steps import agentos_router as agentos_router_step
from agentos.gateway.config import AgentOSRouterConfig, GatewayConfig
from agentos.provider import ChatConfig, Message


class _Provider:
    provider_name = "fake"

    def chat(
        self,
        messages: list[Message],
        tools: list[Any] | None = None,
        config: ChatConfig | None = None,
    ) -> AsyncIterator[Any]:
        raise AssertionError("pipeline test should not start provider chat")

    async def list_models(self) -> list[Any]:
        return []


class _SlowHistoryStrategy:
    requires_history = True

    async def classify(
        self,
        message: str,
        valid_tiers: list[str],
        routing_history: list[dict] | None = None,
        **kwargs: object,
    ) -> tuple[str, float, str, dict]:
        time.sleep(0.08)
        return (
            "c2",
            0.95,
            "llm_judge",
            {
                "route_class": "R2",
                "thinking_mode": "T2",
                "prompt_policy": "P1",
            },
        )


class _MutatingHistoryStrategy:
    requires_history = True

    async def classify(
        self,
        message: str,
        valid_tiers: list[str],
        routing_history: list[dict] | None = None,
        **kwargs: object,
    ) -> tuple[str, float, str, dict]:
        time.sleep(0.08)
        assert routing_history
        routing_history[0]["final_tier"] = "poisoned"
        return (
            "c2",
            0.95,
            "llm_judge",
            {
                "route_class": "R2",
                "thinking_mode": "T2",
                "prompt_policy": "P1",
            },
        )


# How long a test waits for the pipeline to return. It returns as soon as the
# router's own 10 ms limit fires, so a passing run does not wait this long; a
# quarter of a second was the same stopwatch as the one a busy runner beat.
_PIPELINE_PATIENCE = 30.0


def _config_with_router_timeout() -> GatewayConfig:
    return GatewayConfig(agentos_router=AgentOSRouterConfig(routing_timeout_seconds=0.01))


@pytest.mark.asyncio
async def test_agentos_router_timeout_fails_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_router(ctx: TurnContext) -> TurnContext:
        await asyncio.sleep(1.0)
        ctx.model = "should-not-route"
        return ctx

    slow_router.__name__ = "apply_agentos_router"
    monkeypatch.setattr("agentos.engine.steps.apply_agentos_router", slow_router)
    runner = TurnRunner(
        provider_selector=None,
        config=_config_with_router_timeout(),
    )
    provider = _Provider()

    turn, resolved_provider = await asyncio.wait_for(
        runner._run_pipeline(
            "hello",
            "agent:main:test",
            provider,
            None,
            [],
            "system prompt",
            [],
        ),
        timeout=_PIPELINE_PATIENCE,
    )

    assert resolved_provider is provider
    assert turn.model != "should-not-route"
    router_record = next(
        record
        for record in turn.metadata["pipeline_steps"]
        if record.step_name == "apply_agentos_router"
    )
    assert router_record.applied is False
    assert "timed out" in (router_record.fallback_reason or "")


@pytest.mark.asyncio
async def test_agentos_router_timeout_does_not_late_append_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_key = "agent:main:test-router-timeout-history"
    agentos_router_step._history_store.clear()
    monkeypatch.setattr(
        agentos_router_step,
        "_get_strategy",
        lambda _config, _llm_cfg=None: _SlowHistoryStrategy(),
    )
    runner = TurnRunner(
        provider_selector=None,
        config=_config_with_router_timeout(),
    )
    provider = _Provider()

    turn, resolved_provider = await asyncio.wait_for(
        runner._run_pipeline(
            "hello",
            session_key,
            provider,
            None,
            [],
            "system prompt",
            [],
        ),
        timeout=_PIPELINE_PATIENCE,
    )
    await asyncio.sleep(0.1)

    assert resolved_provider is provider
    assert agentos_router_step._history_store.get(session_key) is None
    router_record = next(
        record
        for record in turn.metadata["pipeline_steps"]
        if record.step_name == "apply_agentos_router"
    )
    assert router_record.applied is False
    assert "timed out" in (router_record.fallback_reason or "")


@pytest.mark.asyncio
async def test_agentos_router_timeout_does_not_late_mutate_history_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_key = "agent:main:test-router-timeout-history-mutation"
    original_history = [
        {
            "turn_index": 0,
            "_ts": time.monotonic(),
            "text": "previous",
            "final_tier": "c1",
        }
    ]
    agentos_router_step._history_store.clear()
    agentos_router_step._history_store.set(session_key, original_history)
    monkeypatch.setattr(
        agentos_router_step,
        "_get_strategy",
        lambda _config, _llm_cfg=None: _MutatingHistoryStrategy(),
    )
    runner = TurnRunner(
        provider_selector=None,
        config=_config_with_router_timeout(),
    )
    provider = _Provider()

    turn, resolved_provider = await asyncio.wait_for(
        runner._run_pipeline(
            "hello",
            session_key,
            provider,
            None,
            [],
            "system prompt",
            [],
        ),
        timeout=_PIPELINE_PATIENCE,
    )
    await asyncio.sleep(0.1)

    assert resolved_provider is provider
    stored_history = agentos_router_step._history_store.get(session_key)
    assert stored_history == original_history
    assert stored_history is not None
    assert stored_history[0]["final_tier"] == "c1"
    router_record = next(
        record
        for record in turn.metadata["pipeline_steps"]
        if record.step_name == "apply_agentos_router"
    )
    assert router_record.applied is False
    assert "timed out" in (router_record.fallback_reason or "")


@pytest.mark.asyncio
async def test_agentos_router_timeout_fails_open_for_blocking_router(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The router blocks its thread, as one doing synchronous work would, until
    # the test lets it go. That the pipeline did not wait for it is then seen
    # from the router itself (it has not finished when the pipeline returns),
    # not from a stopwatch: "under 75 ms against an 80 ms sleep" left 5 ms for
    # a busy runner, and one took 133 ms. The limit starts only once the router
    # blocks: a thread that starts later than 10 ms is cancelled before it runs
    # the router, and then there is no blocking router to prove anything with.
    blocking = threading.Event()
    released = threading.Event()
    routed = threading.Event()
    router = RouterStepRunner()

    def run_until_blocking(coro: Coroutine[Any, Any, Any]) -> asyncio.Future[Any]:
        future = router.run(coro)
        assert blocking.wait(_PIPELINE_PATIENCE)
        return future

    monkeypatch.setattr(
        "agentos.engine.runtime.router_step_runner",
        lambda: SimpleNamespace(run=run_until_blocking),
    )

    async def blocking_router(ctx: TurnContext) -> TurnContext:
        blocking.set()
        released.wait(timeout=5.0)
        ctx.model = "should-not-route"
        routed.set()
        return ctx

    blocking_router.__name__ = "apply_agentos_router"
    monkeypatch.setattr("agentos.engine.steps.apply_agentos_router", blocking_router)
    runner = TurnRunner(
        provider_selector=None,
        config=_config_with_router_timeout(),
    )
    provider = _Provider()

    try:
        turn, resolved_provider = await asyncio.wait_for(
            runner._run_pipeline(
                "hello",
                "agent:main:test",
                provider,
                None,
                [],
                "system prompt",
                [],
            ),
            timeout=_PIPELINE_PATIENCE,
        )
        # Back while the router is still blocked: the pipeline did not wait.
        assert not routed.is_set()
        assert resolved_provider is provider
        assert turn.model != "should-not-route"
    finally:
        released.set()
    # The router finishing late changes nothing about the turn already made.
    assert await asyncio.to_thread(routed.wait, 30.0)
    assert turn.model != "should-not-route"
    router_record = next(
        record
        for record in turn.metadata["pipeline_steps"]
        if record.step_name == "apply_agentos_router"
    )
    assert router_record.applied is False
    assert "timed out" in (router_record.fallback_reason or "")


@pytest.mark.asyncio
async def test_pipeline_skips_router_at_four_stuck_threads_then_routes_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Exercise the production default and the pipeline together. Cancel only
    # after each real worker entered synchronous code, even on a busy runner.
    router = RouterStepRunner()
    monkeypatch.setattr("agentos.engine.runtime.router_step_runner", lambda: router)
    release = threading.Event()
    workers: list[threading.Thread] = []
    loop = asyncio.get_running_loop()

    async def blocked(started: asyncio.Event) -> None:
        workers.append(threading.current_thread())
        loop.call_soon_threadsafe(started.set)
        release.wait(_PIPELINE_PATIENCE)

    calls = []

    async def apply_agentos_router(ctx: TurnContext) -> TurnContext:
        calls.append(ctx.message)
        ctx.model = "test-routed"
        return ctx

    monkeypatch.setattr("agentos.engine.steps.apply_agentos_router", apply_agentos_router)
    runner = TurnRunner(provider_selector=None, config=GatewayConfig())
    provider = _Provider()

    async def run(message: str) -> TurnContext:
        turn, resolved = await runner._run_pipeline(
            message, "agent:main:stuck", provider, None, [], "system prompt", []
        )
        assert resolved is provider
        return turn

    try:
        for _ in range(4):
            started = asyncio.Event()
            future = router.run(blocked(started))
            await asyncio.wait_for(started.wait(), timeout=_PIPELINE_PATIENCE)
            future.cancel()
        await asyncio.sleep(0)  # deliver the last cancellation callback
        assert router.stuck_steps == 4
        turn = await run("skip")
        record = next(
            step
            for step in turn.metadata["pipeline_steps"]
            if step.step_name == "apply_agentos_router"
        )
        assert not record.applied
        assert "4 earlier router steps are still stuck" in (record.fallback_reason or "")
        assert turn.model != "test-routed" and calls == []
    finally:
        release.set()
        for worker in workers:
            await asyncio.to_thread(worker.join, _PIPELINE_PATIENCE)

    assert router.stuck_steps == 0
    assert (await run("resume")).model == "test-routed"
    assert calls == ["resume"]
