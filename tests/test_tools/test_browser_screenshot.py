"""The browser tool's ``screenshot``: an image the agent's other tools can use.

Driven through a stateful fake ``agent-browser`` (each engine call is a new
process; its page and an argv log live in JSON files next to it). Like the real
engine, ``screenshot`` writes an image into a directory of its own and answers
with that file's path.
"""

from __future__ import annotations

import ipaddress
import json
import re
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
from agentos.tools.builtin import media as media_mod
from agentos.tools.builtin.artifacts import publish_artifact
from agentos.tools.types import CallerKind, ToolContext, current_tool_context

Browser = Callable[..., Awaitable[str]]

# A 1x1 PNG: enough for a reader that checks the image is one.
_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)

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
state.setdefault("shots", 0)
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

if cmd in state.get("fail", []):
    err(cmd + " broke")
if cmd == "open":
    state["url"] = rest[-1]
    out({"title": "Fake", "url": state["url"], "targetId": "T1"})
elif cmd == "snapshot":
    out({"origin": state["url"], "refs": {"e1": {}}, "snapshot": '- button "Go" [ref=e1]'})
elif cmd == "screenshot":
    state["shots"] += 1
    shots = os.path.join(here, "engine-shots")
    os.makedirs(shots, exist_ok=True)
    path = os.path.join(shots, "screenshot-%d%s" % (state["shots"], state.get("ext", ".png")))
    if not state.get("no_file"):
        with open(path, "wb") as fh:
            fh.write(bytes.fromhex(state["image"]) + bytes([state["shots"]]))
    out({"path": path})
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

_PAGE = "https://example.com/home"
_NAME = re.compile(r"^screenshots/browser-\d{8}-\d{6}-[0-9a-f]{6}\.png$")


@pytest.fixture
def engine(tmp_path: Path) -> Path:
    home = tmp_path / "engine"
    home.mkdir()
    write_fake_engine(home, _FAKE)
    (home / "state.json").write_text(json.dumps({"image": _PNG.hex()}))
    return home


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    return root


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


def _config(engine: Path) -> SimpleNamespace:
    return SimpleNamespace(
        enabled=True,
        headless=True,
        binary_path=_binary(engine),
        cdp_port=0,
        attach_confirmed=False,
        persist_profile=False,
        session_ttl_minutes=15,
        max_sessions=3,
        allowed_domains=[],
        snapshot_max_chars=24000,
        dialog_policy="must_respond",
        dialog_timeout_s=300.0,
        restrict_evaluate=False,
        allow_unsafe_evaluate=False,
    )


def _ctx(workspace: Path, **extra: Any) -> ToolContext:
    return ToolContext(
        caller_kind=CallerKind.WEB,
        workspace_dir=str(workspace),
        artifact_media_root=str(workspace.parent / "media"),
        artifact_session_id="session-1",
        session_key="agent:main:webchat:session-1",
        **extra,
    )


async def _raw(ctx: ToolContext | None, **kwargs: Any) -> str:
    browser = cast(Browser, browser_mod.browser.__wrapped__)
    if ctx is None:
        return await browser(**kwargs)
    token = current_tool_context.set(ctx)
    try:
        return await browser(**kwargs)
    finally:
        current_tool_context.reset(token)


async def _call(ctx: ToolContext | None, **kwargs: Any) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(await _raw(ctx, **kwargs)))


def _commands(engine: Path) -> list[str]:
    """The engine command of every call, in order."""
    commands: list[str] = []
    for line in (engine / "argv.jsonl").read_text().splitlines():
        argv = json.loads(line)
        i = 0
        while i < len(argv):
            if argv[i] in {"--session", "--cdp", "--allowed-domains", "--session-name"}:
                i += 2
            elif argv[i].startswith("--"):
                i += 1
            else:
                break
        commands.append(argv[i])
    return commands


def _set_state(engine: Path, **values: Any) -> None:
    path = engine / "state.json"
    state = json.loads(path.read_text())
    state.update(values)
    path.write_text(json.dumps(state))


def _engine_shots(engine: Path) -> list[Path]:
    shots = engine / "engine-shots"
    return sorted(shots.iterdir()) if shots.exists() else []


def _saved(workspace: Path) -> list[Path]:
    shots = workspace / "screenshots"
    return sorted(shots.iterdir()) if shots.exists() else []


async def _open(engine: Path, ctx: ToolContext | None) -> None:
    browser_mod.configure_browser(_config(engine))
    assert (await _call(ctx, action="navigate", url=_PAGE))["success"] is True


class TestScreenshotInAWorkspace:
    @pytest.mark.asyncio
    async def test_the_image_is_saved_in_the_workspace(self, engine: Path, workspace: Path) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        result = await _call(ctx, action="screenshot")
        assert result["success"] is True
        assert result["action"] == "screenshot"
        assert _NAME.match(result["path"])
        saved = workspace / result["path"]
        assert saved.read_bytes() == _PNG + b"\x01"
        assert result["size_bytes"] == len(_PNG) + 1

    @pytest.mark.asyncio
    async def test_the_answer_names_no_place_outside_the_workspace(
        self, engine: Path, workspace: Path
    ) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        raw = await _raw(ctx, action="screenshot")
        result = json.loads(raw)
        assert "data" not in result
        assert "engine-shots" not in raw
        assert json.dumps(str(workspace))[1:-1] not in raw
        assert not Path(result["path"]).is_absolute()

    @pytest.mark.asyncio
    async def test_nothing_is_left_where_the_engine_wrote_it(
        self, engine: Path, workspace: Path
    ) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        await _call(ctx, action="screenshot")
        assert _engine_shots(engine) == []
        assert len(_saved(workspace)) == 1

    @pytest.mark.asyncio
    async def test_each_screenshot_is_a_file_of_its_own(
        self, engine: Path, workspace: Path
    ) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        first = await _call(ctx, action="screenshot")
        second = await _call(ctx, action="screenshot")
        assert first["path"] != second["path"]
        assert (workspace / first["path"]).read_bytes() == _PNG + b"\x01"
        assert (workspace / second["path"]).read_bytes() == _PNG + b"\x02"

    @pytest.mark.asyncio
    async def test_the_image_tool_can_read_it(self, engine: Path, workspace: Path) -> None:
        ctx = _ctx(workspace, workspace_strict=True)
        await _open(engine, ctx)
        result = await _call(ctx, action="screenshot")
        token = current_tool_context.set(ctx)
        try:
            resolved = media_mod._resolve_media_path(result["path"])
            media_mod._gate_media_strict_read("image", resolved, result["path"])
            data, media_type = await media_mod._read_image_file(result["path"])
        finally:
            current_tool_context.reset(token)
        assert data == _PNG + b"\x01"
        assert media_type == "image/png"

    @pytest.mark.asyncio
    async def test_it_can_be_published_to_the_user(self, engine: Path, workspace: Path) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        result = await _call(ctx, action="screenshot")
        token = current_tool_context.set(ctx)
        try:
            published = json.loads(await publish_artifact(path=result["path"]))
        finally:
            current_tool_context.reset(token)
        assert published["status"] == "published"
        assert published["artifact"]["mime"] == "image/png"

    @pytest.mark.asyncio
    async def test_a_jpeg_from_the_engine_keeps_its_kind(
        self, engine: Path, workspace: Path
    ) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        _set_state(engine, ext=".jpeg")
        result = await _call(ctx, action="screenshot")
        assert result["success"] is True
        assert result["path"].endswith(".jpeg")
        assert (workspace / result["path"]).is_file()

    @pytest.mark.asyncio
    async def test_a_batch_step_saves_one_too(self, engine: Path, workspace: Path) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        result = await _call(
            ctx, action="batch", steps=[{"action": "click", "ref": "e1"}, {"action": "screenshot"}]
        )
        assert result["success"] is True
        (shot,) = [entry for entry in result["results"] if entry["action"] == "screenshot"]
        assert shot["step"] == 2
        assert _NAME.match(shot["path"])
        assert (workspace / shot["path"]).is_file()


class TestScreenshotThatCannotBeSaved:
    @pytest.mark.asyncio
    async def test_a_workspace_that_refuses_the_write_is_not_written_to(
        self, engine: Path, workspace: Path
    ) -> None:
        ctx = _ctx(workspace, workspace_write_deny_globs=["screenshots/**"])
        await _open(engine, ctx)
        result = await _call(ctx, action="screenshot")
        assert result["success"] is False
        assert "write deny policy" in result["error"]
        # Refused before the page is captured: no image exists anywhere.
        assert "screenshot" not in _commands(engine)
        assert _saved(workspace) == []

    @pytest.mark.asyncio
    async def test_an_engine_failure_is_reported_and_leaves_nothing(
        self, engine: Path, workspace: Path
    ) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        _set_state(engine, fail=["screenshot"])
        result = await _call(ctx, action="screenshot")
        assert result["success"] is False
        assert "screenshot broke" in result["error"]
        assert not (workspace / "screenshots").exists()

    @pytest.mark.asyncio
    async def test_an_engine_that_wrote_no_image_is_a_failure(
        self, engine: Path, workspace: Path
    ) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        _set_state(engine, no_file=True)
        result = await _call(ctx, action="screenshot")
        assert result["success"] is False
        assert "no image" in result["error"]
        assert _saved(workspace) == []

    @pytest.mark.asyncio
    async def test_a_private_page_is_still_withheld(self, engine: Path, workspace: Path) -> None:
        ctx = _ctx(workspace)
        await _open(engine, ctx)
        _set_state(engine, url="http://192.168.1.10/admin")
        result = await _call(ctx, action="screenshot")
        assert result["success"] is False
        assert "private/internal" in result["error"]
        assert "screenshot" not in _commands(engine)
        assert _saved(workspace) == []


class TestScreenshotWithoutAWorkspace:
    @pytest.mark.asyncio
    async def test_the_image_stays_where_the_engine_wrote_it(self, engine: Path) -> None:
        await _open(engine, None)
        result = await _call(None, action="screenshot")
        assert result["success"] is True
        assert "path" not in result
        shots = _engine_shots(engine)
        assert len(shots) == 1
        assert json.dumps(str(shots[0]))[1:-1] in result["data"]
        assert result["data"].startswith("<untrusted")
