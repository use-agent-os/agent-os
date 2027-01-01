"""What Telegram polling does about each kind of failed poll (#4338)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from structlog.testing import capture_logs

from agentos.channels import manager as manager_mod
from agentos.channels.manager import ChannelManager
from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
from agentos.gateway.maintenance import GatewayMaintenance

_REFUSED = {
    401: {"ok": False, "error_code": 401, "description": "Unauthorized"},
    404: {"ok": False, "error_code": 404, "description": "Not Found"},
}
_CONFLICT = {
    "ok": False,
    "error_code": 409,
    "description": "Conflict: terminated by other getUpdates request",
}
_real_sleep = asyncio.sleep


class _Telegram:
    """Answers getUpdates from a script and ends the test when it is used up."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *polls: Any) -> None:
        self.polls = list(polls)
        self.asked: list[str] = []
        self.sleeps: list[float] = []
        self.now = 100.0
        self.connected_after: list[tuple[float, bool]] = []
        self.done = asyncio.Event()
        self.channel = TelegramChannel(TelegramChannelConfig(token="secret-token"))
        monkeypatch.setattr("agentos.channels.telegram._monotonic", lambda: self.now)
        monkeypatch.setattr("agentos.channels.telegram.asyncio.sleep", self._sleep)
        client = httpx.AsyncClient(
            base_url="https://api.telegram.org", transport=httpx.MockTransport(self._answer)
        )
        monkeypatch.setattr(self.channel, "_get_client", lambda: client)

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        self.connected_after.append((self.now - 100.0, self.channel._connected))
        await _real_sleep(0)

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        self.asked.append(method)
        if method != "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": {}})
        if not self.polls:
            self.done.set()
            await asyncio.Event().wait()
        poll = self.polls.pop(0)
        if isinstance(poll, Exception):
            raise poll
        if isinstance(poll, httpx.Response):
            return poll
        return httpx.Response(200, json={"ok": True, "result": poll})

    async def run(self) -> None:
        """Poll until the script is used up."""
        self.channel._connected = True
        task = asyncio.create_task(self.channel._poll_loop())
        waiter = asyncio.create_task(self.done.wait())
        async with asyncio.timeout(10):
            await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        for each in (task, waiter):
            each.cancel()
        await asyncio.gather(task, waiter, return_exceptions=True)


def _status(code: int, body: Any = None) -> httpx.Response:
    return httpx.Response(code, json=body) if body is not None else httpx.Response(code)


def _manager(channel: TelegramChannel, monkeypatch: pytest.MonkeyPatch) -> ChannelManager:
    async def dispatch(**_kwargs: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(manager_mod, "run_channel_dispatch", dispatch)
    return ChannelManager({"tg": channel}, None, None)


@pytest.mark.parametrize("code", [401, 404])
async def test_a_refused_token_stops_polling_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    telegram = _Telegram(monkeypatch, [], *[_status(code, _REFUSED[code])] * 50)
    manager = _manager(telegram.channel, monkeypatch)
    try:
        await manager.start_all()
        assert telegram.channel._poll_task is not None
        async with asyncio.timeout(10):
            await asyncio.wait({telegram.channel._poll_task})

        assert telegram.asked.count("getUpdates") == 2
        row = (await manager.runtime_status())["tg"]
        assert (row["state"], row["connected"], row["reconnecting"]) == ("terminal", False, False)
        assert str(code) in row["terminal_reason"]
        assert "secret-token" not in row["terminal_reason"]

        report = await GatewayMaintenance(channel_manager_ref=lambda: manager).sweep()
        assert (report.states, report.restarted) == ({"tg": "terminal"}, [])

        # With a good token again, a restart is the way back.
        telegram.polls = []
        await manager.restart_channel("tg")
        row = (await manager.runtime_status())["tg"]
        assert (row["state"], row["terminal_reason"]) == ("connected", None)
    finally:
        await manager.stop_all()


async def test_a_malformed_token_at_start_is_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    channel = TelegramChannel(TelegramChannelConfig(token="secret-token"))
    channel._client = httpx.AsyncClient(
        base_url="https://api.telegram.org",
        transport=httpx.MockTransport(lambda _request: _status(404, _REFUSED[404])),
    )
    manager = _manager(channel, monkeypatch)
    await manager.start_all()
    row = (await manager.runtime_status())["tg"]
    assert row["state"] == "terminal"
    assert "404" in row["terminal_reason"]
    assert await manager.restart_if_idle("tg") == "terminal"


@pytest.mark.parametrize(
    "answer",
    [
        _status(404),
        _status(404, {"error": "no such route"}),
        _status(409, _CONFLICT),
        _status(502),
        httpx.ReadTimeout("timed out"),
    ],
    ids=["proxy-404", "proxy-404-json", "conflict", "bad-gateway", "network"],
)
async def test_other_failures_back_off_up_to_a_cap_and_log_once(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    telegram = _Telegram(monkeypatch, *[answer] * 10)
    with capture_logs() as logs:
        await telegram.run()

    assert telegram.asked == ["getUpdates"] * 11
    gaps = _gaps(telegram, polls=10)
    assert gaps == [1, 2, 4, 8, 16, 30, 30, 30, 30, 30]
    # The repeats are debug lines, which are not captured when the level is higher.
    errors = [entry for entry in logs if entry["event"] == "telegram.poll_error"]
    assert [entry["failures"] for entry in errors if entry["log_level"] != "debug"] == [1]
    assert (await telegram.channel.health_check()).extra == {"transport": "polling"}


def _gaps(telegram: _Telegram, *, polls: int) -> list[float]:
    """The waits between polls; one the 30 seconds end in is slept in two parts."""
    gaps: list[float] = []
    sleeps = iter(telegram.sleeps)
    was_up = True
    for (_at, up), seconds in zip(telegram.connected_after, sleeps, strict=True):
        if not up and was_up:
            gaps[-1] += seconds
        else:
            gaps.append(seconds)
        was_up = up
    assert len(gaps) == polls
    return gaps


async def test_the_channel_reads_disconnected_after_30_seconds_whatever_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    telegram = _Telegram(monkeypatch, *[_status(502)] * 6)
    await telegram.run()
    # Failures at 0, 1, 3, 7 and 15 s; the next poll would be at 31 s.
    assert telegram.connected_after == [
        (1, True),
        (3, True),
        (7, True),
        (15, True),
        (30, True),
        (31, False),
        (61, False),
    ]


async def test_a_poll_that_succeeds_starts_the_backoff_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    down = _status(502)
    update = [{"update_id": 1}]
    telegram = _Telegram(monkeypatch, down, down, down, update, down, down)
    with capture_logs() as logs:
        await telegram.run()
    assert telegram.sleeps == [1, 2, 4, 1, 2]
    assert [
        entry["event"]
        for entry in logs
        if entry["log_level"] in {"warning", "info"} and "poll" in entry["event"]
    ] == ["telegram.poll_error", "telegram.poll_recovered", "telegram.poll_error"]


async def test_a_conflict_is_logged_with_what_telegram_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    telegram = _Telegram(monkeypatch, _status(409, _CONFLICT))
    with capture_logs() as logs:
        await telegram.run()
    (error,) = [entry for entry in logs if entry["event"] == "telegram.poll_error"]
    assert error["detail"] == _CONFLICT["description"]


async def test_a_flood_waits_as_long_as_telegram_says(monkeypatch: pytest.MonkeyPatch) -> None:
    flood = {"ok": False, "error_code": 429, "parameters": {"retry_after": 17}}
    telegram = _Telegram(monkeypatch, _status(429, flood), _status(429, flood))
    await telegram.run()
    assert telegram.sleeps[0] == 17
    assert _gaps(telegram, polls=2) == [17, 17]
