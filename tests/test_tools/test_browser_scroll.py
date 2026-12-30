"""The browser tool's ``scroll``: how far, which way, and inside what.

Driven through a stateful fake ``agent-browser`` that keeps how far the page
and one container (``#feed``) have been scrolled in a JSON file next to itself
(each engine call is a new process). Like the real engine it takes whatever
direction and amount it is given without complaint, so what the tool lets
through is what these tests look at.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlparse

import pytest
from test_tools.browser_fake_engine import write_fake_engine

from agentos.tools import agent_browser
from agentos.tools.browser_supervisor import SUPERVISOR_REGISTRY
from agentos.tools.builtin import browser as browser_mod

Browser = Callable[..., Awaitable[str]]

# One page with a "Top" link (ref e1) and a container, #feed. Each 1000 px the
# page is scrolled down brings one more "Item N" link into it; each 1000 px
# #feed is scrolled down brings one more "Post N" link. A scroll inside any
# other selector fails the way the engine fails for an element it cannot find.
_FAKE = r"""
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
state_path = os.path.join(here, "state.json")
log_path = os.path.join(here, "argv.jsonl")
argv = sys.argv[1:]
with open(log_path, "a") as fh:
    fh.write(json.dumps(argv) + "\n")
try:
    state = json.load(open(state_path))
except Exception:
    state = {}
state.setdefault("url", "about:blank")
state.setdefault("page", {"x": 0, "y": 0})
state.setdefault("feed", {"x": 0, "y": 0})
value_flags = {"--session", "--cdp", "--allowed-domains", "--session-name"}
i = 0; cmd = None; rest = []
while i < len(argv):
    tok = argv[i]
    if tok in value_flags:
        i += 2; continue
    if tok.startswith("--"):
        i += 1; continue
    cmd = tok; rest = argv[i + 1:]; break

def save():
    json.dump(state, open(state_path, "w"))

def out(d):
    save(); print(json.dumps({"success": True, "data": d, "error": None})); sys.exit(0)

def err(msg):
    save(); print(json.dumps({"success": False, "data": None, "error": msg})); sys.exit(0)

if cmd == "open":
    state["url"] = rest[-1]; state["page"] = {"x": 0, "y": 0}; state["feed"] = {"x": 0, "y": 0}
    out({"title": "Fake", "url": state["url"], "targetId": "T1"})
elif cmd == "snapshot":
    lines = ['- link "Top" [ref=e1]']
    refs = {"e1": {}}
    for n in range(state["page"]["y"] // 1000):
        lines.append('- link "Item %d" [ref=e%d]' % (n + 1, 100 + n)); refs["e%d" % (100 + n)] = {}
    for n in range(state["feed"]["y"] // 1000):
        lines.append('- link "Post %d" [ref=e%d]' % (n + 1, 200 + n)); refs["e%d" % (200 + n)] = {}
    out({"origin": state["url"], "refs": refs, "snapshot": "\n".join(lines)})
elif cmd == "scroll":
    args = list(rest); where = "page"
    if "-s" in args:
        at = args.index("-s"); selector = args[at + 1]; del args[at:at + 2]
        if selector != "#feed":
            err("Element not found: %s. Verify the selector, role, or name is correct and "
                "the element exists in the DOM." % selector)
        where = "feed"
    direction = args[0] if args else "down"
    amount = int(args[1]) if len(args) > 1 and args[1].isdigit() else 300
    axis, sign = {"down": ("y", 1), "up": ("y", -1), "right": ("x", 1), "left": ("x", -1)}.get(
        direction, ("y", 1))
    state[where][axis] = max(0, state[where][axis] + sign * amount)
    out({"scrolled": True})
elif cmd == "eval":
    expr = rest[0] if rest else ""
    if "location.href" in expr:
        out({"result": state["url"]})
    out({"result": "evaluated"})
elif cmd == "get":
    what = rest[0] if rest else ""
    if what == "cdp-url":
        err("no CDP endpoint in the fake")  # keeps the supervisor detached: no dial
    if what == "title":
        out({"title": "Title of " + state["url"]})
    err("unknown get " + what)
elif cmd == "tab":
    out({"tabs": [{"active": True, "label": None, "tabId": "t1", "targetId": "T1",
                   "title": "Fake", "type": "page", "url": state["url"]}]})
elif cmd == "close":
    out({"closed": True})
else:
    out({"ok": True, "command": cmd, "args": rest})
"""

_PAGE = "https://example.com/feed"


@pytest.fixture
def engine(tmp_path: Path) -> Path:
    write_fake_engine(tmp_path, _FAKE)
    return tmp_path


@pytest.fixture(autouse=True)
def _reset() -> Any:
    SUPERVISOR_REGISTRY.stop_all()
    agent_browser.close_all_sessions()
    browser_mod.reset_browser_runtime()
    yield
    SUPERVISOR_REGISTRY.stop_all()
    agent_browser.close_all_sessions()
    browser_mod.reset_browser_runtime()


@pytest.fixture(autouse=True)
def no_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hostnames pass the SSRF check without a DNS lookup; IP literals still get the
    real check (it resolves nothing), so a private address stays private."""
    real = browser_mod.validate_http_url_for_fetch

    def check(url: str) -> None:
        try:
            ipaddress.ip_address(urlparse(url).hostname or "")
        except ValueError:
            return None
        real(url)

    monkeypatch.setattr(browser_mod, "validate_http_url_for_fetch", check)


def _binary(engine: Path) -> str:
    name = "agent-browser.bat" if (engine / "agent-browser.bat").exists() else "agent-browser"
    return str(engine / name)


def _config(engine: Path, **overrides: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "enabled": True,
        "headless": True,
        "binary_path": _binary(engine),
        "cdp_port": 0,
        "attach_confirmed": False,
        "persist_profile": False,
        "session_ttl_minutes": 15,
        "max_sessions": 3,
        "allowed_domains": [],
        "snapshot_max_chars": 24000,
        "dialog_policy": "must_respond",
        "dialog_timeout_s": 300.0,
        "restrict_evaluate": False,
        "allow_unsafe_evaluate": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


async def _call(**kwargs: Any) -> dict[str, Any]:
    browser = cast(Browser, browser_mod.browser.__wrapped__)
    return cast(dict[str, Any], json.loads(await browser(**kwargs)))


def _commands(engine: Path) -> list[list[str]]:
    """Every engine invocation so far, reduced to the command and its operands."""
    calls: list[list[str]] = []
    log = engine / "argv.jsonl"
    if not log.exists():
        return calls
    for line in log.read_text().splitlines():
        argv = json.loads(line)
        i = 0
        while i < len(argv):
            if argv[i] in {"--session", "--cdp", "--allowed-domains", "--session-name"}:
                i += 2
            elif argv[i].startswith("--"):
                i += 1
            else:
                break
        calls.append(argv[i:])
    return calls


def _scrolls(engine: Path) -> list[list[str]]:
    return [c for c in _commands(engine) if c[0] == "scroll"]


def _state(engine: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((engine / "state.json").read_text()))


async def _open(engine: Path) -> None:
    browser_mod.configure_browser(_config(engine))
    assert (await _call(action="navigate", url=_PAGE))["success"] is True


class TestHowFarAndWhichWay:
    @pytest.mark.asyncio
    async def test_with_nothing_said_it_is_the_engines_own_step_down(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="scroll")
        assert result == {"success": True, "action": "scroll", "page": "unchanged"}
        assert _scrolls(engine) == [["scroll", "down"]]
        assert _state(engine)["page"] == {"x": 0, "y": 300}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("direction", ["up", "down", "left", "right"])
    async def test_each_direction_reaches_the_engine(self, engine: Path, direction: str) -> None:
        await _open(engine)
        result = await _call(action="scroll", direction=direction)
        assert result["success"] is True
        assert _scrolls(engine) == [["scroll", direction]]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("amount", [1200, "1200"])
    async def test_an_amount_is_how_many_pixels(self, engine: Path, amount: Any) -> None:
        await _open(engine)
        result = await _call(action="scroll", amount=amount)
        assert result["success"] is True
        assert _scrolls(engine) == [["scroll", "down", "1200"]]
        assert _state(engine)["page"] == {"x": 0, "y": 1200}

    @pytest.mark.asyncio
    async def test_sideways_by_an_amount(self, engine: Path) -> None:
        await _open(engine)
        await _call(action="scroll", direction="right", amount=700)
        await _call(action="scroll", direction="left", amount=100)
        assert _scrolls(engine) == [["scroll", "right", "700"], ["scroll", "left", "100"]]
        assert _state(engine)["page"] == {"x": 600, "y": 0}

    @pytest.mark.asyncio
    async def test_the_answer_shows_what_scrolling_brought_in(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="scroll", amount=2000)
        assert result["page"] == "changed"
        assert "Item 1" in result["snapshot"]
        assert "Item 2" in result["snapshot"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("amount", [-1, 100_001, "lots", "1.5", 1.5, True, "-200"])
    async def test_an_amount_that_is_not_a_sensible_pixel_count_is_refused(
        self, engine: Path, amount: Any
    ) -> None:
        # The engine takes any of these and scrolls its own default instead.
        browser_mod.configure_browser(_config(engine))
        result = await _call(action="scroll", amount=amount)
        assert result["success"] is False
        assert "amount" in result["error"]
        assert _commands(engine) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("direction", ["sideways", "DOWN", "bottom"])
    async def test_a_direction_the_engine_would_quietly_ignore_is_refused(
        self, engine: Path, direction: str
    ) -> None:
        browser_mod.configure_browser(_config(engine))
        result = await _call(action="scroll", direction=direction)
        assert result["success"] is False
        for name in ("up", "down", "left", "right"):
            assert name in result["error"]
        assert _commands(engine) == []


class TestInsideAContainer:
    @pytest.mark.asyncio
    async def test_a_selector_names_what_to_scroll(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="scroll", selector="#feed")
        assert result["success"] is True
        assert _scrolls(engine) == [["scroll", "down", "-s", "#feed"]]
        assert _state(engine)["feed"] == {"x": 0, "y": 300}
        assert _state(engine)["page"] == {"x": 0, "y": 0}

    @pytest.mark.asyncio
    async def test_with_a_direction_and_an_amount(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="scroll", direction="down", amount=2500, selector="#feed")
        assert result["page"] == "changed"
        assert "Post 2" in result["snapshot"]
        assert _scrolls(engine) == [["scroll", "down", "2500", "-s", "#feed"]]

    @pytest.mark.asyncio
    async def test_a_container_that_is_not_there_is_the_engines_error(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="scroll", selector="#nope")
        assert result["success"] is False
        assert result["error"].startswith("Element not found: #nope.")

    @pytest.mark.asyncio
    async def test_an_option_shaped_selector_never_reaches_the_engine(self, engine: Path) -> None:
        browser_mod.configure_browser(_config(engine))
        result = await _call(action="scroll", selector="--some-flag")
        assert result["success"] is False
        assert "option" in result["error"]
        assert _commands(engine) == []


class TestScrollInABatch:
    @pytest.mark.asyncio
    async def test_steps_take_the_same_fields(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(
            action="batch",
            steps=[
                {"action": "scroll", "amount": 3000},
                {"action": "scroll", "direction": "down", "amount": 1000, "selector": "#feed"},
            ],
        )
        assert result["success"] is True
        assert result["completed"] == 2
        assert "Item 3" in result["snapshot"]
        assert "Post 1" in result["snapshot"]
        assert _scrolls(engine) == [
            ["scroll", "down", "3000"],
            ["scroll", "down", "1000", "-s", "#feed"],
        ]

    @pytest.mark.asyncio
    async def test_a_bad_amount_stops_the_batch_before_it_starts(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(
            action="batch",
            steps=[{"action": "scroll"}, {"action": "scroll", "amount": "lots"}],
        )
        assert result["success"] is False
        assert "step 2" in result["error"]
        assert "Nothing was run" in result["error"]
        assert _scrolls(engine) == []
