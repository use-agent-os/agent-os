"""End to end on scratch state: real TurnRunner turns, real ``agentos`` CLI.

Owner turns run through the real turn pipeline (input stage, prompt assembly,
finalizer, ``capture_turn``) with a scripted model and an in-memory session
store; the review happens through the real root CLI app. Only the terminal
check is stubbed, since a test runner has no TTY.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from agentos.cli import learning_cmd
from agentos.cli.main import app
from agentos.engine.runtime import TurnRunner
from agentos.gateway.config import AgentOSRouterConfig, AttachmentsConfig, GatewayConfig
from agentos.learning.preferences import CONTEXT_SECTION
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.types import CallerKind, OperatorOrigin, ToolContext
from tests.fakes import ScriptedProvider, done, text

cli = CliRunner()


class _Selector:
    def __init__(self, provider: ScriptedProvider) -> None:
        self.provider = provider
        self.current_config = SimpleNamespace(model="scripted/model")

    def clone(self) -> _Selector:
        return self

    def resolve(self) -> ScriptedProvider:
        return self.provider

    def override_model(self, model: str) -> None:
        self.current_config = SimpleNamespace(model=model)


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(state))
    monkeypatch.delenv("AGENTOS_SESSION_KEY", raising=False)
    monkeypatch.setattr(learning_cmd, "_owner_at_terminal", lambda: None)

    def no_model(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("no auxiliary model call is allowed")

    monkeypatch.setattr("agentos.provider.auxiliary.get_auxiliary_client", no_model)
    return state


@pytest.fixture
async def manager(tmp_path: Path) -> AsyncIterator[SessionManager]:
    storage = SessionStorage(":memory:")
    await storage.connect()
    yield SessionManager(storage, inject_time_prefix=False, checkpoint_workspace_dir=tmp_path)
    await storage.close()


def _prefs(*args: str) -> Any:
    out = cli.invoke(app, ["skills", "learned", "preferences", *args])
    assert out.exit_code == 0, out.output
    return json.loads(out.output) if "--json" in args else out.output


def _system(record: Any) -> str:
    return str(getattr(record.config, "system", "") or "")


class _Owner:
    """Runs one owner turn per call through a real TurnRunner."""

    def __init__(self, manager: SessionManager, tmp_path: Path) -> None:
        self.manager = manager
        self.provider = ScriptedProvider([[text("ok"), done("end_turn")]])
        self.runner = TurnRunner(
            provider_selector=_Selector(self.provider),
            session_manager=manager,
            config=GatewayConfig(
                attachments=AttachmentsConfig(media_root=str(tmp_path / "media")),
                agentos_router=AgentOSRouterConfig(enabled=False),
            ),
        )

    async def turn(self, conversation: str, message: str, *, owner: bool = True) -> Any:
        key = f"agent:main:cli:{conversation}"
        if await self.manager.get_session(key) is None:
            await self.manager.create(key)
        await self.manager.append_message(key, "user", message)
        ctx = ToolContext(
            caller_kind=CallerKind.CLI,
            agent_id="main",
            session_key=key,
            operator_origin=(
                OperatorOrigin(surface="cli", via="operator_secret") if owner else None
            ),
            owner_request=message if owner else None,
        )
        async for _ in self.runner.run(
            message, key, tool_context=ctx, history_has_persisted_user=True
        ):
            pass
        return self.provider.calls[-1]


async def test_owner_flow_from_opt_in_to_clear(scratch, manager, tmp_path):
    owner = _Owner(manager, tmp_path)
    prefs_file = scratch / "learning" / "preferences.json"

    # Off by default: three conversations change nothing on disk.
    for conv in ("c1", "c2", "c3"):
        await owner.turn(conv, "Please review the PR before merging")
    assert not prefs_file.exists()
    assert _prefs("--json")["enabled"] is False

    _prefs("enable", "--yes")
    # A non-owner turn (no proved operator) and repeats in one conversation.
    for conv in ("x1", "x2", "x3"):
        await owner.turn(conv, "review before merge", owner=False)
    await owner.turn("c4", "review before merge")
    await owner.turn("c4", "review before merge again")
    await owner.turn("c5", "Nhớ xem lại code trước khi merge nhé")
    assert _prefs("--json")["items"] == []
    await owner.turn("c6", "don't merge until I review it")

    (item,) = _prefs("--json")["items"]
    assert (item["preference"], item["status"], item["count"]) == (
        "workflow.review_before_merge",
        "pending",
        3,
    )
    raw = prefs_file.read_text(encoding="utf-8")
    assert "Nhớ" not in raw and "agent:main:cli" not in raw and "until I review" not in raw

    # Pending is not applied.
    call = await owner.turn("c7", "status?")
    assert CONTEXT_SECTION not in _system(call)

    accepted = _prefs("accept", item["id"], "--yes", "--json")
    call = await owner.turn("c8", "status?")
    assert f"## {CONTEXT_SECTION}" in _system(call)
    assert accepted["instruction"] in _system(call)
    # A system-prompt section, not a message: no message carries it.
    assert all(accepted["instruction"] not in str(m.content) for m in call.messages)
    # Not in USER.md either.
    assert not any(
        accepted["instruction"] in p.read_text(encoding="utf-8")
        for p in scratch.rglob("USER.md")
    )

    # Nor is it in the persisted transcript.
    transcript = await manager.get_transcript("agent:main:cli:c8")
    assert all(accepted["instruction"] not in str(e.content) for e in transcript)

    # A turn the owner did not prove does not get it.
    call = await owner.turn("c9", "status?", owner=False)
    assert CONTEXT_SECTION not in _system(call)

    # Disable, enable and revoke apply from the next turn of the same conversation.
    _prefs("disable")
    call = await owner.turn("c8", "status?")
    assert CONTEXT_SECTION not in _system(call)

    _prefs("enable", "--yes")
    call = await owner.turn("c8", "status?")
    assert CONTEXT_SECTION in _system(call)

    assert _prefs("revoke", item["id"], "--json")["status"] == "revoked"
    call = await owner.turn("c8", "status?")
    assert CONTEXT_SECTION not in _system(call)

    _prefs("clear", "--yes")
    assert not prefs_file.exists()
    status = _prefs("--json")
    assert isinstance(status.pop("revision"), str)
    assert status == {
        "enabled": False,
        "activatedAt": "",
        "items": [],
        "suppressed": {},
    }


async def test_delegate_review_feedback_workflow_end_to_end(scratch, manager, tmp_path):
    """Owner turns -> workflow suggestion -> dispatcher review -> system prompt section."""
    from agentos.gateway.access import ConnectionSurface
    from agentos.gateway.auth import AccessContext
    from agentos.gateway.rpc import RpcContext, get_dispatcher

    operator = RpcContext(
        conn_id="c",
        access=AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via="file",
        ),
        config=None,
    )

    async def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
        res = await get_dispatcher().dispatch("r", method, params, operator)
        assert res.ok, res.error
        assert isinstance(res.payload, dict)
        return res.payload

    owner = _Owner(manager, tmp_path)
    view = await rpc("learning.preferences.list", {})
    view = await rpc(
        "learning.preferences.update",
        {"action": "enable", "confirmed": True, "revision": view["revision"]},
    )
    # One conversation says it in one message (EN), one spreads it over turns,
    # one says it in Vietnamese; turns the owner did not prove never count.
    await owner.turn("w1", "Delegate the coding to Codex, then review it and give feedback")
    await owner.turn("w2", "please delegate the implementation to a subagent")
    await owner.turn("w2", "now review the result")
    await owner.turn("w2", "and give it feedback")
    for conv in ("n1", "n2", "n3"):
        await owner.turn(conv, "delegate the coding, then review it and give feedback", owner=False)
    assert (await rpc("learning.preferences.list", {}))["items"] == []
    await owner.turn("w3", "Giao việc code cho Codex, sau đó xem lại kết quả rồi góp ý nhé")

    view = await rpc("learning.preferences.list", {})
    (item,) = view["items"]
    assert (item["kind"], item["count"], item["steps"]) == (
        "workflow",
        3,
        ["delegate:code", "review:result", "feedback:result"],
    )
    raw = (scratch / "learning" / "preferences.json").read_text(encoding="utf-8")
    assert "Codex" not in raw and "Giao" not in raw and "agent:main:cli" not in raw

    # Pending changes nothing, and no skill is installed from the draft.
    call = await owner.turn("w4", "status?")
    assert CONTEXT_SECTION not in _system(call)
    assert not list(scratch.rglob("SKILL.md"))

    view = await rpc(
        "learning.preferences.update",
        {"action": "accept", "id": item["id"], "confirmed": True, "revision": view["revision"]},
    )
    call = await owner.turn("w5", "status?")
    assert view["items"][0]["instruction"] in _system(call)
    assert not list(scratch.rglob("SKILL.md"))
    # Not for a turn the owner did not prove.
    call = await owner.turn("w6", "status?", owner=False)
    assert CONTEXT_SECTION not in _system(call)
