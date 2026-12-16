"""``browser`` is in the request from the first turn, or not on the surface at all.

It used to be a deferred tool. A Claude Code CLI provider keeps the tool list
it started with, so ``browser`` loaded mid-turn with ``tool_search`` was refused
there with "No such tool", and a subagent, which has one turn, never reached
it. Now the tool is offered up front whenever it can run (enabled, binary found,
attach mode consented to) and is hidden from both the request and the
``tool_search`` catalog otherwise.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.engine.runtime import TurnRunner
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools import agent_browser, deferred
from agentos.tools.builtin import browser as browser_mod
from agentos.tools.deferred import (
    DEFERRED_BUILTIN_TOOLS,
    TOOL_SEARCH_NAME,
    hydrate_loaded_tools,
    persist_loaded_with,
    surface_for_turn,
)
from agentos.tools.registry import get_default_registry
from agentos.tools.types import CallerKind, ToolContext

SESSION = "agent:main:browser-eager-test"


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    browser_mod.reset_browser_runtime()
    deferred.forget_session(SESSION)
    yield
    browser_mod.reset_browser_runtime()
    deferred.forget_session(SESSION)


def _configure(monkeypatch: pytest.MonkeyPatch, *, binary: bool = True, **overrides: Any) -> None:
    """Apply a browser config; ``binary`` decides whether the engine is found."""
    monkeypatch.setattr(
        agent_browser, "resolve_binary", lambda: "/opt/fake/agent-browser" if binary else None
    )
    settings: dict[str, Any] = {"enabled": True, "cdp_port": 0, "attach_confirmed": False}
    settings.update(overrides)
    browser_mod.configure_browser(SimpleNamespace(**settings))


def _turn_ctx(caller_kind: CallerKind = CallerKind.WEB) -> ToolContext:
    """The tool context a turn runs with, after the runtime capability denies."""
    runner = object.__new__(TurnRunner)
    runner._tool_registry = get_default_registry()
    ctx = ToolContext(caller_kind=caller_kind, agent_id="main", session_key=SESSION)
    return TurnRunner._apply_runtime_capability_denies(runner, ctx)


def _surface(ctx: ToolContext) -> tuple[list[str], list[str], str]:
    """``(request tool names, tool_search catalog names, tool_search description)``."""
    registry = get_default_registry()
    request = registry.request_tool_definitions(ctx)
    catalog = [rt.spec.name for rt in registry.deferred_tools(ctx)]
    search = next((d.description for d in request if d.name == TOOL_SEARCH_NAME), "")
    return [d.name for d in request], catalog, search


def test_hiding_browser_takes_one_schema_off_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The documented "70 to 41" counts ``browser``; without it, one fewer."""
    _configure(monkeypatch)
    shown = _surface(_turn_ctx())[0]
    _configure(monkeypatch, binary=False)
    hidden = _surface(_turn_ctx())[0]

    assert set(shown) - set(hidden) == {"browser"}
    assert len(shown) - len(hidden) == 1


def test_configure_sets_the_consent_flag_and_reset_clears_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert agent_browser.attach_confirmed() is False

    _configure(monkeypatch, cdp_port=9222, attach_confirmed=True)
    assert agent_browser.attach_confirmed() is True

    browser_mod.reset_browser_runtime()
    assert agent_browser.attach_confirmed() is False
    assert agent_browser.is_attach_mode() is False

    # The adapter's own entry points carry the flag too.
    agent_browser.configure_browser(SimpleNamespace(cdp_port=9222, attach_confirmed=True))
    assert agent_browser.attach_confirmed() is True
    agent_browser.reset_browser_runtime()
    assert agent_browser.attach_confirmed() is False


@pytest.mark.parametrize("binary", [True, False], ids=["binary", "no-binary"])
async def test_a_direct_call_in_unconfirmed_attach_mode_names_the_setting(
    monkeypatch: pytest.MonkeyPatch, binary: bool
) -> None:
    """Hidden or not, a call that still arrives hears which setting is missing."""
    _configure(monkeypatch, binary=binary, cdp_port=9222, attach_confirmed=False)
    rt = get_default_registry().get("browser")
    assert rt is not None

    result = json.loads(await rt.handler(action="snapshot"))

    assert result["success"] is False
    assert "browser.attach_confirmed" in result["error"]
    assert "not available" not in result["error"]


def test_browser_is_not_a_deferred_builtin() -> None:
    assert "browser" not in DEFERRED_BUILTIN_TOOLS
    rt = get_default_registry().get("browser")
    assert rt is not None
    assert rt.spec.defer_loading is False


def test_available_browser_is_in_the_request_and_not_in_the_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch)

    names, catalog, search = _surface(_turn_ctx())

    assert "browser" in names
    assert "browser" not in catalog
    assert search, "tool_search still lists the rest of the long tail"
    assert "- browser:" not in search


@pytest.mark.parametrize(
    "settings",
    [{"binary": False}, {"enabled": False}],
    ids=["no-binary", "disabled"],
)
def test_unavailable_browser_is_in_neither(
    monkeypatch: pytest.MonkeyPatch, settings: dict[str, Any]
) -> None:
    _configure(monkeypatch, **settings)

    names, catalog, search = _surface(_turn_ctx())

    assert "browser" not in names
    assert "browser" not in catalog
    assert "- browser:" not in search


def test_unconfirmed_attach_mode_hides_the_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, cdp_port=9222, attach_confirmed=False)

    assert agent_browser.attach_confirmed() is False
    assert agent_browser.browser_available() is False
    names, catalog, search = _surface(_turn_ctx())
    assert "browser" not in names
    assert "browser" not in catalog
    assert "- browser:" not in search
    # The operator's browser view still says which setting is missing.
    refusal = browser_mod.attach_refusal()
    assert refusal is not None and "browser.attach_confirmed" in refusal


def test_confirmed_attach_mode_offers_the_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, cdp_port=9222, attach_confirmed=True)

    assert agent_browser.attach_confirmed() is True
    assert agent_browser.browser_available() is True
    names, catalog, _search = _surface(_turn_ctx())
    assert "browser" in names
    assert "browser" not in catalog
    assert browser_mod.attach_refusal() is None


def test_reconfiguring_consent_moves_the_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, cdp_port=9222, attach_confirmed=True)
    assert "browser" in _surface(_turn_ctx())[0]

    _configure(monkeypatch, cdp_port=9222, attach_confirmed=False)
    assert "browser" not in _surface(_turn_ctx())[0]

    # Managed mode never needs the consent.
    _configure(monkeypatch, cdp_port=0, attach_confirmed=False)
    assert "browser" in _surface(_turn_ctx())[0]


def test_subagent_has_browser_on_its_first_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subagent has one turn: nothing it must load first is reachable."""
    _configure(monkeypatch)
    ctx = _turn_ctx(CallerKind.SUBAGENT)

    names, catalog, _search = _surface(ctx)
    assert "browser" in names
    assert "browser" not in catalog

    surface = surface_for_turn(get_default_registry(), ctx)
    assert surface is not None
    assert surface.loaded == []
    assert "browser" in [d.name for d in surface.tool_definitions()]
    assert surface.is_pending("browser") is False


@pytest.mark.parametrize("available", [True, False], ids=["available", "hidden"])
async def test_a_session_that_loaded_browser_before_still_builds_its_surface(
    monkeypatch: pytest.MonkeyPatch, available: bool
) -> None:
    """Sessions saved while ``browser`` was deferred list it as loaded."""
    _configure(monkeypatch, binary=available)
    storage = SessionStorage(":memory:")
    await storage.connect()
    try:
        manager = SessionManager(storage)
        persist = persist_loaded_with(manager, SESSION, "sid-1")
        assert persist is not None
        await persist(["browser", "http_request"])

        assert await hydrate_loaded_tools(manager, SESSION) == ["browser", "http_request"]
        ctx = _turn_ctx()
        surface = surface_for_turn(get_default_registry(), ctx, session_manager=manager)

        assert surface is not None
        assert surface.loaded == ["http_request"]
        assert surface.is_pending("browser") is False
        names = [d.name for d in surface.tool_definitions()]
        assert names.count("browser") == (1 if available else 0)
        assert names[-1] == "http_request"
    finally:
        await storage.close()
