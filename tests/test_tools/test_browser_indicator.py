"""The sign on a tab AgentOS is driving: when it goes up, when it comes down,
and that the model never sees it. The engine's spawn is replaced, so nothing
runs; the page script itself is covered by ``test_browser_engine_live.py``.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.tools import agent_browser, browser_indicator
from agentos.tools.builtin import browser as browser_mod

KEY = "default"  # the tool's session key outside a turn


class _Engine:
    """Records engine commands; a click on ``@next`` opens another page."""

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.url = "https://example.com/"
        self.mark_error: Exception | None = None

    async def __call__(self, argv: list[str], _timeout: float) -> dict[str, Any]:
        command, args = self._split(argv)
        if args == browser_indicator.MARK_ARGS:
            self.commands.append("MARK")
            if self.mark_error is not None:
                raise self.mark_error
            return self._ok({"result": True})
        if args == browser_indicator.CLEAR_ARGS:
            self.commands.append("CLEAR")
            return self._ok({"result": True})
        self.commands.append(command)
        if command == "open":
            self.url = args[-1]
        if command == "click" and args == ["@next"]:
            self.url = "https://example.com/next"
        title = browser_indicator.TITLE_PREFIX + "Inbox"
        if command == "snapshot":
            return self._ok({"origin": self.url, "refs": {}, "snapshot": f"page {self.url}"})
        if command == "tab":
            return self._ok({"tabs": [{"tabId": "t1", "title": title, "url": self.url}]})
        return self._ok({"title": title, "url": self.url})

    @staticmethod
    def _ok(data: dict[str, Any]) -> dict[str, Any]:
        return {"success": True, "data": data, "error": None}

    @staticmethod
    def _split(argv: list[str]) -> tuple[str, list[str]]:
        rest = argv[1:]
        while rest and rest[0].startswith("--"):
            rest = rest[2:] if rest[0] in {"--session", "--cdp"} else rest[1:]
        return rest[0], rest[1:]


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Engine]:
    fake = _Engine()

    async def no_supervisor(_key: str) -> None:
        return None

    monkeypatch.setattr(agent_browser, "_spawn_and_collect", fake)
    monkeypatch.setattr(agent_browser, "_spawn_detached_close", lambda _session: None)
    monkeypatch.setattr(browser_mod, "_ensure_supervisor", no_supervisor)
    monkeypatch.setattr(browser_mod, "validate_http_url_for_fetch", lambda _url: None)
    yield fake
    agent_browser.close_all_sessions()
    browser_mod.reset_browser_runtime()


def _configure(**overrides: Any) -> None:
    settings = {"binary_path": sys.executable, "cdp_port": 9222, "attach_confirmed": True}
    browser_mod.configure_browser(SimpleNamespace(**{**settings, **overrides}))


async def _call(**kwargs: Any) -> dict[str, Any]:
    return json.loads(await browser_mod.browser.__wrapped__(**kwargs))


async def _drain() -> None:
    tasks = list(agent_browser._indicator_tasks)
    await asyncio.gather(*tasks)


async def test_navigate_marks_the_page_it_opened(engine: _Engine) -> None:
    _configure()
    await _call(action="navigate", url="https://example.com/")
    assert engine.commands[0] == "open"
    assert engine.commands.count("MARK") == 1


async def test_an_action_marks_the_tab_before_it_acts(engine: _Engine) -> None:
    _configure()
    await _call(action="click", ref="@e1")
    assert engine.commands[:2] == ["MARK", "click"]


async def test_an_action_that_opens_a_page_marks_that_page_too(engine: _Engine) -> None:
    _configure()
    await _call(action="navigate", url="https://example.com/")
    engine.commands.clear()
    result = await _call(action="click", ref="@next")
    assert result["page"] == "new"
    assert engine.commands[0] == "MARK"
    assert engine.commands[-1] == "MARK"


async def test_a_batch_marks_the_page_it_ends_on(engine: _Engine) -> None:
    _configure()
    await _call(action="navigate", url="https://example.com/")
    engine.commands.clear()
    await _call(action="batch", steps=[{"action": "click", "ref": "@next"}])
    assert engine.commands[0] == "MARK"
    assert engine.commands[-1] == "MARK"


async def test_a_screenshot_is_taken_without_the_sign(engine: _Engine) -> None:
    _configure()
    await _call(action="click", ref="@e1")
    engine.commands.clear()
    await _call(action="screenshot")
    assert engine.commands == ["CLEAR", "screenshot", "MARK"]


async def test_close_takes_the_sign_down(engine: _Engine) -> None:
    _configure()
    await _call(action="click", ref="@e1")
    engine.commands.clear()
    await _call(action="close")
    assert engine.commands == ["CLEAR"]


async def test_the_end_of_the_turn_takes_the_sign_down_once(engine: _Engine) -> None:
    _configure()
    await _call(action="click", ref="@e1")
    engine.commands.clear()
    agent_browser.turn_ended(KEY)
    await _drain()
    agent_browser.turn_ended(KEY)
    await _drain()
    assert engine.commands == ["CLEAR"]


async def test_a_turn_without_a_browser_starts_nothing(engine: _Engine) -> None:
    _configure()
    agent_browser.turn_ended("some-other-session")
    await _drain()
    assert engine.commands == []


@pytest.mark.parametrize(
    "overrides",
    [{"tab_indicator": False}, {"cdp_port": 0, "headless": True}],
    ids=["switched off", "headless"],
)
async def test_no_sign_when_off_or_nobody_can_see_it(
    engine: _Engine, overrides: dict[str, Any]
) -> None:
    _configure(**overrides)
    await _call(action="navigate", url="https://example.com/")
    await _call(action="click", ref="@e1")
    assert "MARK" not in engine.commands


async def test_a_visible_managed_browser_is_marked(engine: _Engine) -> None:
    _configure(cdp_port=0, headless=False)
    await _call(action="navigate", url="https://example.com/")
    assert "MARK" in engine.commands


async def test_a_sign_that_fails_does_not_fail_the_action(engine: _Engine) -> None:
    _configure()
    engine.mark_error = TimeoutError()
    result = await _call(action="click", ref="@e1")
    assert result["success"] is True


async def test_an_open_dialog_is_not_marked_over(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A native dialog blocks the page's scripts; a mark would hang on it."""
    _configure()
    monkeypatch.setattr(browser_mod, "_pending_dialog", lambda _key: True)
    await _call(action="click", ref="@e1")
    assert "MARK" not in engine.commands


async def test_the_model_never_sees_the_prefix(engine: _Engine) -> None:
    _configure()
    for call in ({"action": "navigate", "url": "https://example.com/"}, {"action": "tabs"}):
        text = json.dumps(await _call(**call), ensure_ascii=False)
        assert "Inbox" in text
        assert "AgentOS⁠" not in text
        assert "\\u2060" not in text
