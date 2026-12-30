"""The browser tool's ``hover``, ``forward`` and ``reload``.

Driven through a stateful fake ``agent-browser`` that keeps a history of
addresses in a JSON file next to itself (each engine call is a new process).
Its ``open`` behaves the way Chromium does: the address the page is already on
loads a new document in place, and an address that differs from it only in its
fragment moves within the document it has.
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

# Every page shows its address and how many documents the tab has loaded, a
# "Menu" button (ref e3) and a "Next" link (ref e4). Hovering e3 shows a
# "Submenu" button (ref e5) until the next document. Clicking e4 opens
# state["next_url"].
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
state.setdefault("history", ["about:blank"])
state.setdefault("at", 0)
state.setdefault("doc", 0)
state.setdefault("menu", False)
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

def here_url():
    return state["history"][state["at"]]

def new_document():
    state["doc"] += 1; state["menu"] = False

def go(url):
    current = here_url()
    if url == current and "#" not in url:
        new_document()  # the same address: loaded again, in place
        return
    state["history"] = state["history"][: state["at"] + 1] + [url]
    state["at"] += 1
    if not ("#" in url and url.split("#")[0] == current.split("#")[0]):
        new_document()  # anything but a move within the document

if cmd == "open":
    if rest[-1] in state.get("unreachable", []):
        err("net::ERR_CONNECTION_REFUSED")
    go(rest[-1])
    out({"title": "Fake", "url": here_url(), "targetId": "T1"})
elif cmd == "snapshot":
    lines = ['- heading "%s document %d" [level=1, ref=e1]' % (here_url(), state["doc"]),
             '- button "Menu" [ref=e3]', '- link "Next" [ref=e4]']
    refs = {"e1": {}, "e3": {}, "e4": {}}
    if state["menu"]:
        lines.append('- button "Submenu" [ref=e5]'); refs["e5"] = {}
    out({"origin": here_url(), "refs": refs, "snapshot": "\n".join(lines)})
elif cmd == "hover":
    target = rest[0].lstrip("@")
    if target not in ("e1", "e3", "e4", "e5"):
        err("Unknown ref: " + target)
    if target == "e3":
        state["menu"] = True
    out({"hovered": rest[0]})
elif cmd == "click":
    if rest[0].lstrip("@") == "e4":
        go(state.get("next_url", "https://example.com/next"))
    out({"clicked": rest[0]})
elif cmd == "back":
    if state["at"] > 0:
        state["at"] -= 1; new_document()
    out({"url": here_url()})
elif cmd == "forward":
    if state["at"] < len(state["history"]) - 1:
        state["at"] += 1; new_document()
    out({"url": here_url()})
elif cmd == "reload":
    new_document()
    out({"url": here_url()})
elif cmd == "eval":
    expr = rest[0] if rest else ""
    if "location.href" in expr:
        if state.get("no_url"):
            err("no page to evaluate in")
        out({"result": here_url()})
    out({"result": "evaluated"})
elif cmd == "get":
    what = rest[0] if rest else ""
    if what == "cdp-url":
        err("no CDP endpoint in the fake")  # keeps the supervisor detached: no dial
    if what == "title":
        out({"title": "Title of " + here_url()})
    if what == "text":
        out({"origin": here_url(), "text": "text of document %d" % state["doc"]})
    err("unknown get " + what)
elif cmd == "tab":
    out({"tabs": [{"active": True, "label": None, "tabId": "t1", "targetId": "T1",
                   "title": "Fake", "type": "page", "url": here_url()}]})
elif cmd == "close":
    out({"closed": True})
else:
    out({"ok": True, "command": cmd, "args": rest})
"""

_FIRST = "https://example.com/first"
_SECOND = "https://example.com/second"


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


def _sent(engine: Path, command: str) -> list[list[str]]:
    return [c for c in _commands(engine) if c[0] == command]


def _state(engine: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((engine / "state.json").read_text()))


def _set_state(engine: Path, **values: Any) -> None:
    state = _state(engine)
    state.update(values)
    (engine / "state.json").write_text(json.dumps(state))


async def _open(engine: Path, *urls: str, **overrides: Any) -> None:
    browser_mod.configure_browser(_config(engine, **overrides))
    for url in urls or (_FIRST,):
        assert (await _call(action="navigate", url=url))["success"] is True


class TestHover:
    @pytest.mark.asyncio
    async def test_the_engine_hovers_over_that_element(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="hover", ref="e3")
        assert result["success"] is True
        assert result["action"] == "hover"
        assert _sent(engine, "hover") == [["hover", "e3"]]

    @pytest.mark.asyncio
    async def test_the_answer_shows_what_the_hover_brought_up(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="hover", ref="e3")
        assert result["page"] == "changed"
        assert "Submenu" in result["snapshot"]
        assert "e5" in result["snapshot"]

    @pytest.mark.asyncio
    async def test_a_hover_that_shows_nothing_new_says_so(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="hover", ref="e4")
        assert result == {"success": True, "action": "hover", "page": "unchanged"}

    @pytest.mark.asyncio
    async def test_it_needs_an_element(self, engine: Path) -> None:
        browser_mod.configure_browser(_config(engine))
        result = await _call(action="hover")
        assert result["success"] is False
        assert "hover requires a ref" in result["error"]
        assert _commands(engine) == []

    @pytest.mark.asyncio
    async def test_an_option_shaped_ref_never_reaches_the_engine(self, engine: Path) -> None:
        browser_mod.configure_browser(_config(engine))
        result = await _call(action="hover", ref="--some-flag")
        assert result["success"] is False
        assert "option" in result["error"]
        assert _commands(engine) == []

    @pytest.mark.asyncio
    async def test_an_element_that_is_not_there_is_the_engines_error(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="hover", ref="e99")
        assert result == {"success": False, "error": "Unknown ref: e99"}

    @pytest.mark.asyncio
    async def test_a_batch_can_hover_then_use_what_came_up(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(
            action="batch",
            steps=[{"action": "hover", "ref": "e3"}, {"action": "hover", "ref": "e5"}],
        )
        assert result["success"] is True
        assert result["completed"] == 2
        assert "Submenu" in result["snapshot"]
        assert _sent(engine, "hover") == [["hover", "e3"], ["hover", "e5"]]

    @pytest.mark.asyncio
    async def test_a_batch_does_not_hover_on_a_private_page(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, history=["http://192.168.1.10/admin"], at=0)
        result = await _call(action="batch", steps=[{"action": "hover", "ref": "e3"}])
        assert result["success"] is False
        assert "private/internal" in result["failed"]["error"]
        assert _sent(engine, "hover") == []


class TestForward:
    @pytest.mark.asyncio
    async def test_it_returns_to_the_page_back_left(self, engine: Path) -> None:
        await _open(engine, _FIRST, _SECOND)
        assert (await _call(action="back"))["page"] == "new"
        result = await _call(action="forward")
        assert result["success"] is True
        assert result["action"] == "forward"
        assert result["page"] == "new"
        assert _SECOND in result["snapshot"]
        assert _sent(engine, "forward") == [["forward"]]

    @pytest.mark.asyncio
    async def test_with_nothing_ahead_the_page_is_unchanged(self, engine: Path) -> None:
        await _open(engine, _FIRST, _SECOND)
        result = await _call(action="forward")
        assert result == {"success": True, "action": "forward", "page": "unchanged"}

    @pytest.mark.asyncio
    async def test_a_private_page_ahead_is_withheld(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, history=[_FIRST, "http://192.168.1.10/admin"], at=0)
        result = await _call(action="forward")
        assert result["success"] is True
        assert result["page"] == "withheld"
        assert "snapshot" not in result

    @pytest.mark.asyncio
    async def test_a_batch_reads_the_page_forward_lands_on(self, engine: Path) -> None:
        await _open(engine, _FIRST, _SECOND)
        result = await _call(
            action="batch",
            steps=[{"action": "back"}, {"action": "forward"}, {"action": "url"}],
        )
        assert result["success"] is True
        assert _SECOND in json.dumps(result["results"])
        assert _sent(engine, "forward") == [["forward"]]


class TestReload:
    @pytest.mark.asyncio
    async def test_it_opens_the_address_the_page_is_on_again(self, engine: Path) -> None:
        await _open(engine)
        before = _state(engine)["doc"]
        result = await _call(action="reload")
        assert result["success"] is True
        assert result["action"] == "reload"
        assert result["url"] == _FIRST
        assert _state(engine)["doc"] == before + 1
        assert _sent(engine, "open") == [["open", _FIRST], ["open", _FIRST]]

    @pytest.mark.asyncio
    async def test_the_engines_own_reload_is_never_used(self, engine: Path) -> None:
        # The engine's reload repeats the request that produced the page, and
        # for the answer to a submitted form that sends the form again.
        await _open(engine)
        await _call(action="reload")
        await _call(action="batch", steps=[{"action": "reload"}])
        assert _sent(engine, "reload") == []

    @pytest.mark.asyncio
    async def test_the_answer_is_the_whole_view_of_the_new_document(self, engine: Path) -> None:
        await _open(engine)
        await _call(action="hover", ref="e3")
        result = await _call(action="reload")
        assert "page" not in result
        assert "Menu" in result["snapshot"]
        assert "Next" in result["snapshot"]
        assert "Submenu" not in result["snapshot"]

    @pytest.mark.asyncio
    async def test_history_keeps_its_place(self, engine: Path) -> None:
        await _open(engine, _FIRST, _SECOND)
        await _call(action="reload")
        state = _state(engine)
        assert state["history"] == ["about:blank", _FIRST, _SECOND]
        assert state["at"] == 2

    @pytest.mark.asyncio
    async def test_an_address_with_a_fragment_still_gets_a_new_document(self, engine: Path) -> None:
        # Opening the address the page is on moves within the document when it
        # has a fragment, so the document is loaded without it first.
        page = "https://example.com/app#/orders"
        await _open(engine, page)
        before = _state(engine)["doc"]
        result = await _call(action="reload")
        assert result["success"] is True
        assert result["url"] == page
        assert _state(engine)["doc"] == before + 1
        assert _sent(engine, "open")[1:] == [["open", "https://example.com/app"], ["open", page]]

    @pytest.mark.asyncio
    async def test_a_private_page_is_not_loaded_again(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, history=["http://192.168.1.10/admin"], at=0)
        result = await _call(action="reload")
        assert result["success"] is False
        assert "192.168.1.10" in result["error"]
        assert _sent(engine, "open") == [["open", _FIRST]]

    @pytest.mark.asyncio
    async def test_a_private_page_with_a_fragment_is_not_loaded_again(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, history=["http://192.168.1.10/admin#/users"], at=0)
        result = await _call(action="reload")
        assert result["success"] is False
        assert "192.168.1.10" in result["error"]
        assert _sent(engine, "open") == [["open", _FIRST]]

    @pytest.mark.asyncio
    async def test_a_page_outside_the_allowlist_is_not_loaded_again(self, engine: Path) -> None:
        await _open(engine, allowed_domains=["example.com"])
        _set_state(engine, history=["https://elsewhere.test/page"], at=0)
        result = await _call(action="reload")
        assert result["success"] is False
        assert "allowed_domains" in result["error"]
        assert _sent(engine, "open") == [["open", _FIRST]]

    @pytest.mark.asyncio
    async def test_with_no_page_to_ask_there_is_nothing_to_reload(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, no_url=True)
        result = await _call(action="reload")
        assert result["success"] is False
        assert "navigate" in result["error"]
        assert _sent(engine, "open") == [["open", _FIRST]]

    @pytest.mark.asyncio
    async def test_a_load_that_fails_is_the_engines_error(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, unreachable=[_FIRST])
        result = await _call(action="reload")
        assert result == {"success": False, "error": "net::ERR_CONNECTION_REFUSED"}

    @pytest.mark.asyncio
    async def test_a_fragment_page_whose_document_fails_to_load_says_so(self, engine: Path) -> None:
        page = "https://example.com/app#/orders"
        await _open(engine, page)
        _set_state(engine, unreachable=["https://example.com/app"])
        result = await _call(action="reload")
        assert result == {"success": False, "error": "net::ERR_CONNECTION_REFUSED"}
        assert _sent(engine, "open")[1:] == [["open", "https://example.com/app"]]

    @pytest.mark.asyncio
    async def test_in_a_batch_the_step_carries_the_page_and_no_second_look_follows(
        self, engine: Path
    ) -> None:
        await _open(engine)
        result = await _call(
            action="batch",
            steps=[{"action": "reload"}, {"action": "get_text"}],
        )
        assert result["success"] is True
        assert result["completed"] == 2
        assert result["results"][0]["action"] == "reload"
        assert result["results"][0]["url"] == _FIRST
        assert "page" not in result
        assert len(_sent(engine, "snapshot")) == 2  # navigate's and reload's own

    @pytest.mark.asyncio
    async def test_in_a_batch_it_answers_for_the_steps_before_it_too(self, engine: Path) -> None:
        # Like navigate: the step read the page it opened, so the batch neither
        # looks again nor asks which tab the earlier steps ended in.
        await _open(engine)
        result = await _call(
            action="batch",
            steps=[{"action": "hover", "ref": "e3"}, {"action": "reload"}],
        )
        assert result["success"] is True
        assert "page" not in result
        assert "Submenu" not in json.dumps(result)
        assert _sent(engine, "tab") == []
