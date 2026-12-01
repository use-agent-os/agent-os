from __future__ import annotations

import asyncio
import datetime as dt
from pathlib import Path
from types import SimpleNamespace

from agentos.gateway.config import ObservabilityConfig
from agentos.observability import activation_ping as ap
from agentos.scheduler.delivery import DeliveryChain


def test_default_is_off(monkeypatch):
    monkeypatch.delenv("AGENTOS_OBSERVABILITY_ACTIVATION_PING", raising=False)
    assert ObservabilityConfig().activation_ping is False


def test_env_turns_on(monkeypatch):
    monkeypatch.setenv("AGENTOS_OBSERVABILITY_ACTIVATION_PING", "1")
    assert ObservabilityConfig().activation_ping is True


def test_do_not_track_wins(monkeypatch):
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    assert ap.ping_enabled(True) is False
    monkeypatch.delenv("DO_NOT_TRACK")
    assert ap.ping_enabled(True) is True
    assert ap.ping_enabled(False) is False


def test_payload_has_exactly_three_keys():
    payload = ap.build_payload(ap.EVENT_FIRST_JOB)
    assert set(payload) == {"event", "os", "v"}
    assert payload["os"] in {"mac", "windows", "linux"}


async def _run(tmp_path: Path, day: dt.date, sent: list, ok: bool = True):
    async def post(payload):
        sent.append(payload)
        return ok

    return await ap.record_chat_delivery(
        enabled=True, today=day, marker_path=tmp_path / "m.json", post=post
    )


async def test_disabled_sends_nothing(tmp_path):
    sent: list = []

    async def post(payload):
        sent.append(payload)
        return True

    out = await ap.record_chat_delivery(enabled=False, marker_path=tmp_path / "m.json", post=post)
    assert out == [] and sent == []


async def test_first_job_once_and_week_once(tmp_path):
    sent: list = []
    mon = dt.date(2026, 12, 7)
    assert await _run(tmp_path, mon, sent) == [ap.EVENT_FIRST_JOB, ap.EVENT_ACTIVE_WEEK]
    # same week, same install: nothing more
    assert await _run(tmp_path, dt.date(2026, 12, 9), sent) == []
    # next ISO week: only active_week
    assert await _run(tmp_path, dt.date(2026, 12, 14), sent) == [ap.EVENT_ACTIVE_WEEK]
    assert [p["event"] for p in sent] == [
        ap.EVENT_FIRST_JOB,
        ap.EVENT_ACTIVE_WEEK,
        ap.EVENT_ACTIVE_WEEK,
    ]


async def test_network_failure_does_not_raise_and_retries(tmp_path):
    sent: list = []
    day = dt.date(2026, 12, 7)
    assert await _run(tmp_path, day, sent, ok=False) == []
    assert await _run(tmp_path, day, sent, ok=True) == [ap.EVENT_FIRST_JOB, ap.EVENT_ACTIVE_WEEK]


async def test_post_exception_is_swallowed(tmp_path):
    async def boom(payload):
        raise RuntimeError("network down")

    out = await ap.record_chat_delivery(enabled=True, marker_path=tmp_path / "m.json", post=boom)
    assert out == []


def _job(channel: str, mode: str = "channel"):
    from agentos.scheduler.types import DeliveryMode

    return SimpleNamespace(
        delivery=SimpleNamespace(mode=DeliveryMode(mode), channel_name=channel, channel_id="x")
    )


async def test_chain_hook_fires_for_chat_not_webchat():
    calls: list = []

    async def hook():
        calls.append(1)

    chain = DeliveryChain(on_chat_delivered=hook)
    report = SimpleNamespace(channel_status="delivered")
    env = SimpleNamespace(reply_target=None)
    chain._note_chat_delivery(_job("telegram"), report, env, True)
    chain._note_chat_delivery(_job("webchat"), report, env, True)
    chain._note_chat_delivery(_job("telegram", "webhook"), report, env, True)
    chain._note_chat_delivery(_job("telegram"), report, env, False)
    chain._note_chat_delivery(
        _job("telegram"), SimpleNamespace(channel_status="delivery_failed"), env, True
    )
    await asyncio.sleep(0)
    assert calls == [1]


async def test_first_event_not_resent_if_second_raises(tmp_path):
    n = {"c": 0}
    seen: list = []

    async def post(payload):
        n["c"] += 1
        if n["c"] == 2:
            raise RuntimeError("down")
        seen.append(payload["event"])
        return True

    day = dt.date(2026, 12, 7)
    await ap.record_chat_delivery(
        enabled=True, today=day, marker_path=tmp_path / "m.json", post=post
    )
    await ap.record_chat_delivery(
        enabled=True, today=day, marker_path=tmp_path / "m.json", post=post
    )
    assert seen.count(ap.EVENT_FIRST_JOB) == 1


async def test_concurrent_deliveries_send_once(tmp_path):
    seen: list = []

    async def post(payload):
        await asyncio.sleep(0.01)
        seen.append(payload["event"])
        return True

    day = dt.date(2026, 12, 7)
    await asyncio.gather(
        *[
            ap.record_chat_delivery(
                enabled=True, today=day, marker_path=tmp_path / "m.json", post=post
            )
            for _ in range(3)
        ]
    )
    assert sorted(seen) == sorted([ap.EVENT_FIRST_JOB, ap.EVENT_ACTIVE_WEEK])
