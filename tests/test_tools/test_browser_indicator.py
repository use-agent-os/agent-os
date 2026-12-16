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
from agentos.tools.browser_supervisor import SUPERVISOR_REGISTRY
from agentos.tools.builtin import browser as browser_mod

KEY = "default"  # the tool's session key outside a turn


class _Engine:
    """Records engine commands; a click on ``@next`` opens another page."""

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.url = "https://example.com/"
        self.mark_error: Exception | None = None
        self.tab = 1

    async def __call__(self, argv: list[str], _timeout: float) -> dict[str, Any]:
        command, args = self._split(argv)
        owner = argv[argv.index("--session") + 1]
        if args == browser_indicator.mark_args(owner):
            self.commands.append("MARK")
            if self.mark_error is not None:
                raise self.mark_error
            return self._ok({"result": f"sign of {self.url} in tab {self.tab}"})
        if args == browser_indicator.HIDE_ARGS:
            self.commands.append("HIDE")
            return self._ok({"result": True})
        if args == browser_indicator.clear_args(owner):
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
    assert engine.commands == ["HIDE", "screenshot", "MARK"]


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


class _Supervisor:
    """Stands in for the CDP supervisor: two open tabs, records what runs on them."""

    active = True

    def __init__(self) -> None:
        self.ran: list[tuple[str, str]] = []

    def page_sessions(self) -> list[str]:
        return ["old-tab", "new-tab"]

    def run_on_page(self, page: str, expression: str, _timeout: float) -> None:
        self.ran.append((page, expression))

    def stop(self) -> None:
        pass


@pytest.fixture
def supervisor(monkeypatch: pytest.MonkeyPatch) -> _Supervisor:
    fake = _Supervisor()
    monkeypatch.setattr(SUPERVISOR_REGISTRY, "get", lambda _key: fake)
    monkeypatch.setattr(browser_mod, "_merge_supervisor", lambda _key, _payload: None)
    monkeypatch.setattr(browser_mod, "_pending_dialog", lambda _key: False)
    return fake


async def test_moving_to_another_tab_clears_the_one_left(
    engine: _Engine, supervisor: _Supervisor
) -> None:
    """A link or the operator can change the active tab, and the engine only
    reaches that one: the sign would stay on the tab the agent has left."""
    _configure()
    await _call(action="click", ref="@e1")
    await _drain()
    assert supervisor.ran == []

    engine.tab = 2
    await _call(action="click", ref="@e1")
    await _drain()
    session = agent_browser.get_session(KEY)
    assert session is not None and "tab 2" in session.sign_id
    script = browser_indicator.clear_js(session.engine_session_name, keep=session.sign_id)
    assert sorted(supervisor.ran) == [("new-tab", script), ("old-tab", script)]


async def test_the_end_of_the_turn_clears_every_tab(
    engine: _Engine, supervisor: _Supervisor
) -> None:
    _configure()
    await _call(action="click", ref="@e1")
    agent_browser.turn_ended(KEY)
    await _drain()
    session = agent_browser.get_session(KEY)
    assert session is not None
    script = browser_indicator.clear_js(session.engine_session_name)
    assert sorted(supervisor.ran) == [("new-tab", script), ("old-tab", script)]


async def test_a_mark_made_while_the_last_turn_clears_is_not_forgotten(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure()
    await _call(action="click", ref="@e1")
    session = agent_browser.get_session(KEY)
    assert session is not None

    async def clear_meets_next_turn(_session: Any) -> None:
        await agent_browser.mark_tab(KEY)

    monkeypatch.setattr(agent_browser, "_clear_pages", clear_meets_next_turn)
    await agent_browser.clear_tab(KEY)
    assert session.marked is True


def test_each_session_owns_its_sign() -> None:
    assert browser_indicator.mark_args("a") != browser_indicator.mark_args("b")
    assert browser_indicator.clear_args("a") != browser_indicator.clear_args("b")
