"""The browser tool's ``wait``: for a selector or a time, for text, for an address.

Driven through a stateful fake ``agent-browser`` that keeps its page (an address
and the text on it) in a JSON file next to itself; each engine call is a new
process. Its ``wait`` answers the way the real engine does: at once when the
condition already holds, and with ``Wait timed out after 25000ms`` when it does
not -- without waiting, so no test sleeps.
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

# One page: state["url"] with state["text"] on it. A click on ref e2 moves the
# page to state["next_url"] and shows state["next_text"].
_FAKE = r"""
import fnmatch, json, os, sys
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
state.setdefault("text", "Loading")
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

def timed_out():
    err("Wait timed out after 25000ms")

if cmd == "open":
    state["url"] = rest[-1]
    out({"title": "Fake", "url": state["url"], "targetId": "T1"})
elif cmd == "snapshot":
    lines = ['- heading "%s" [level=1, ref=e1]' % state["text"], '- button "Pay" [ref=e2]']
    out({"origin": state["url"], "refs": {"e1": {}, "e2": {}}, "snapshot": "\n".join(lines)})
elif cmd == "click":
    if rest[0].lstrip("@") == "e2" and state.get("next_url"):
        state["url"] = state.pop("next_url")
        state["text"] = state.pop("next_text", state["text"])
    out({"clicked": rest[0]})
elif cmd == "wait":
    if rest[0] == "--text":
        if rest[1] in state["text"]:
            out({"text": rest[1], "waited": "text"})
        timed_out()
    if rest[0] == "--url":
        pattern = rest[1]
        if "*" in pattern and fnmatch.fnmatchcase(state["url"], pattern):
            out({"url": state["url"]})
        if "*" not in pattern and pattern in state["url"]:
            out({"url": state["url"]})
        timed_out()
    if rest[0] in state.get("missing", []):
        timed_out()
    out({"waited": rest[0]})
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

_PAGE = "https://example.com/checkout"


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


def _waits(engine: Path) -> list[list[str]]:
    """The waits the tool asked for, without the load-state wait it settles with."""
    return [c for c in _commands(engine) if c[0] == "wait" and c[1:2] != ["--load"]]


def _set_state(engine: Path, **values: Any) -> None:
    path = engine / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    state.update(values)
    path.write_text(json.dumps(state))


async def _open(engine: Path, **overrides: Any) -> None:
    browser_mod.configure_browser(_config(engine, **overrides))
    assert (await _call(action="navigate", url=_PAGE))["success"] is True


class TestWaitForText:
    @pytest.mark.asyncio
    async def test_the_engine_is_asked_to_wait_for_that_text(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, text="Order placed")
        result = await _call(action="wait", text="Order placed")
        assert result["success"] is True
        assert result["action"] == "wait"
        assert _waits(engine) == [["wait", "--text", "Order placed"]]

    @pytest.mark.asyncio
    async def test_the_answer_is_the_page_the_text_appeared_on(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, text="Order placed")
        result = await _call(action="wait", text="Order placed")
        assert result["page"] == "changed"
        assert "Order placed" in json.dumps(result)

    @pytest.mark.asyncio
    async def test_text_that_never_appears_says_what_to_check(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="wait", text="order placed")
        assert result["success"] is False
        assert "25s" in result["error"]
        assert "case-sensitive" in result["error"]
        assert "snapshot" in result["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", ["-5", "- item", "--two words", "-"])
    async def test_text_that_only_looks_like_an_option_is_still_text(
        self, engine: Path, text: str
    ) -> None:
        await _open(engine)
        _set_state(engine, text=f"Total: {text}")
        result = await _call(action="wait", text=text)
        assert result["success"] is True
        assert _waits(engine) == [["wait", "--text", text]]

    @pytest.mark.asyncio
    async def test_a_private_page_is_not_searched_for_text(self, engine: Path) -> None:
        # Whether the text is there is page content: the same answer a read gets.
        await _open(engine)
        _set_state(engine, url="http://192.168.1.10/admin", text="root password")
        result = await _call(action="wait", text="root password")
        assert result["success"] is False
        assert "private/internal" in result["error"]
        assert _waits(engine) == []


class TestWaitForAddress:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("pattern", ["**/checkout", "example.com/check"])
    async def test_the_engine_is_asked_to_wait_for_that_address(
        self, engine: Path, pattern: str
    ) -> None:
        await _open(engine)
        result = await _call(action="wait", url=pattern)
        assert result["success"] is True
        assert _waits(engine) == [["wait", "--url", pattern]]

    @pytest.mark.asyncio
    async def test_the_pattern_is_not_an_address_to_open(self, engine: Path) -> None:
        # Outside the allowlist and private: refused as a place to go, fine as a
        # pattern to compare the current address with.
        await _open(engine, allowed_domains=["example.com"])
        result = await _call(action="wait", url="http://192.168.1.10/**")
        assert result["success"] is False
        assert "Timed out" in result["error"]
        assert [c for c in _commands(engine) if c[0] == "open"] == [["open", _PAGE]]

    @pytest.mark.asyncio
    async def test_an_address_that_never_matches_says_what_to_check(self, engine: Path) -> None:
        await _open(engine)
        result = await _call(action="wait", url="**/receipt")
        assert result["success"] is False
        assert "25s" in result["error"]
        assert "url" in result["error"]

    @pytest.mark.asyncio
    async def test_landing_on_a_private_address_withholds_the_page(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, url="http://192.168.1.10/admin", text="root password")
        result = await _call(action="wait", url="**/admin")
        assert result["success"] is True
        assert result["page"] == "withheld"
        assert "root password" not in json.dumps(result)


class TestWaitForASelectorOrATime:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("condition", ["#receipt", "@e2", "1500"])
    async def test_a_condition_goes_to_the_engine_as_before(
        self, engine: Path, condition: str
    ) -> None:
        await _open(engine)
        result = await _call(action="wait", condition=condition)
        assert result["success"] is True
        assert _waits(engine) == [["wait", condition]]

    @pytest.mark.asyncio
    async def test_a_selector_that_never_matches_says_what_to_check(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, missing=["#receipt"])
        result = await _call(action="wait", condition="#receipt")
        assert result["success"] is False
        assert "25s" in result["error"]
        assert "snapshot" in result["error"]

    @pytest.mark.asyncio
    async def test_another_engine_error_is_passed_on_as_it_is(
        self, engine: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _open(engine)
        real = agent_browser.run_command

        async def run(session_key: str, command: str, *args: Any, **kwargs: Any) -> Any:
            if command == "wait":
                return {"success": False, "error": "Invalid selector: ]["}
            return await real(session_key, command, *args, **kwargs)

        monkeypatch.setattr(agent_browser, "run_command", run)
        result = await _call(action="wait", condition="][")
        assert result == {"success": False, "error": "Invalid selector: ]["}


class TestWhatAWaitTakes:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fields",
        [
            {},
            {"text": "   "},
            {"condition": "#receipt", "text": "Order placed"},
            {"text": "Order placed", "url": "**/receipt"},
            {"condition": "500", "url": "**/receipt"},
            {"condition": "#receipt", "text": "Order placed", "url": "**/receipt"},
        ],
    )
    async def test_it_takes_exactly_one_thing_to_wait_for(
        self, engine: Path, fields: dict[str, str]
    ) -> None:
        browser_mod.configure_browser(_config(engine))
        result = await _call(action="wait", **fields)
        assert result["success"] is False
        assert "one of" in result["error"]
        for name in ("condition", "text", "url"):
            assert name in result["error"]
        assert _commands(engine) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("field", "value"),
        [("text", "--url"), ("text", "--fn"), ("url", "--text"), ("url", "--download")],
    )
    async def test_an_option_shaped_value_never_reaches_the_engine(
        self, engine: Path, field: str, value: str
    ) -> None:
        browser_mod.configure_browser(_config(engine))
        result = await _call(action="wait", **{field: value})
        assert result["success"] is False
        assert "option" in result["error"]
        assert _commands(engine) == []


class TestWaitInABatch:
    @pytest.mark.asyncio
    async def test_a_click_then_the_page_it_leads_to(self, engine: Path) -> None:
        await _open(engine)
        _set_state(engine, next_url="https://example.com/receipt", next_text="Order placed")
        result = await _call(
            action="batch",
            steps=[
                {"action": "click", "ref": "e2"},
                {"action": "wait", "url": "**/receipt"},
                {"action": "wait", "text": "Order placed"},
            ],
        )
        assert result["success"] is True
        assert result["completed"] == 3
        assert _waits(engine) == [
            ["wait", "--url", "**/receipt"],
            ["wait", "--text", "Order placed"],
        ]

    @pytest.mark.asyncio
    async def test_a_wait_for_two_things_stops_the_batch_before_it_starts(
        self, engine: Path
    ) -> None:
        await _open(engine)
        result = await _call(
            action="batch",
            steps=[
                {"action": "click", "ref": "e2"},
                {"action": "wait", "text": "Order placed", "url": "**/receipt"},
            ],
        )
        assert result["success"] is False
        assert "step 2" in result["error"]
        assert "Nothing was run" in result["error"]
        assert [c for c in _commands(engine) if c[0] == "click"] == []

    @pytest.mark.asyncio
    async def test_a_wait_that_times_out_stops_the_batch_with_the_same_advice(
        self, engine: Path
    ) -> None:
        await _open(engine)
        result = await _call(
            action="batch",
            steps=[
                {"action": "wait", "text": "Order placed"},
                {"action": "click", "ref": "e2"},
            ],
        )
        assert result["success"] is False
        assert "case-sensitive" in result["failed"]["error"]
        assert [c for c in _commands(engine) if c[0] == "click"] == []
