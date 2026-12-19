"""``learning.preferences.list`` / ``.update`` through the real RPC dispatcher.

Operator-only (no agent binding, a proved operator connection on the control
surface), explicit ``confirmed: true`` on every change, stale ``revision``
refused atomically, and a signed request from a paired device.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc.device_classes import device_method_class
from agentos.learning import preferences as prefs_mod
from agentos.learning.preferences import PreferenceLearner

LIST = "learning.preferences.list"
UPDATE = "learning.preferences.update"
FLOW = "Delegate the coding to a subagent, then review it and give feedback"


@pytest.fixture
def learner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PreferenceLearner:
    monkeypatch.setattr(prefs_mod, "learning_dir", lambda: tmp_path / "learning")
    return PreferenceLearner()


def _ctx(
    *,
    agent: str | None = None,
    via: str | None = "file",
    surface: ConnectionSurface = ConnectionSurface.CONTROL,
) -> RpcContext:
    access = AccessContext(
        surface=surface,
        admitted=True,
        credential_verified=True,
        agent=AgentBinding(via=agent) if agent else None,
        operator_via=None if agent else via,
    )
    return RpcContext(conn_id="c", access=access, config=None)


async def _call(method: str, params: Any, ctx: RpcContext | None = None) -> Any:
    return await get_dispatcher().dispatch("r", method, params, ctx or _ctx())


async def _ok(method: str, params: Any) -> dict[str, Any]:
    res = await _call(method, params)
    assert res.ok, res.error
    assert isinstance(res.payload, dict)
    return res.payload


async def _update(action: str, revision: str, **params: Any) -> dict[str, Any]:
    return await _ok(UPDATE, {"action": action, "confirmed": True, "revision": revision, **params})


def _raise_workflow(learner: PreferenceLearner) -> None:
    for sid in ("s1", "s2", "s3"):
        learner.observe(agent_id="main", session_id=sid, text=FLOW)


async def test_list_is_off_and_empty_by_default(learner):
    view = await _ok(LIST, {})
    assert view["enabled"] is False and view["items"] == [] and view["suppressed"] == {}
    assert view["activatedAt"] == "" and isinstance(view["revision"], str)
    assert not learner.path.exists()


async def test_owner_lifecycle_through_the_dispatcher(learner):
    view = await _ok(LIST, {})
    view = await _update("enable", view["revision"])
    assert view["enabled"] is True and view["activatedAt"]
    _raise_workflow(learner)
    view = await _ok(LIST, {})
    (item,) = view["items"]
    assert (item["kind"], item["status"], item["count"]) == ("workflow", "pending", 3)
    assert item["steps"] == ["delegate:code", "review:result", "feedback:result"]
    assert item["draft"].startswith("---\n")

    view = await _update("edit", view["revision"], id=item["id"], variant="confirm")
    assert view["items"][0]["variant"] == "confirm"
    view = await _update("accept", view["revision"], id=item["id"])
    assert view["items"][0]["status"] == "accepted"
    block = learner.context_block("main")
    assert block is not None and view["items"][0]["instruction"] in block

    view = await _update("revoke", view["revision"], id=item["id"])
    assert view["items"] == [] and item["preference"] in view["suppressed"]["main"]
    view = await _update("disable", view["revision"])
    assert view["enabled"] is False
    view = await _update("clear", view["revision"])
    assert view == {
        "enabled": False,
        "activatedAt": "",
        "revision": view["revision"],
        "items": [],
        "suppressed": {},
    }
    assert not learner.path.exists()


async def test_dismiss_through_the_dispatcher(learner):
    learner.enable()
    _raise_workflow(learner)
    view = await _ok(LIST, {})
    view = await _update("dismiss", view["revision"], id=view["items"][0]["id"])
    assert view["items"] == []


@pytest.mark.parametrize(
    "params",
    [
        {"action": "enable", "revision": "x"},
        {"action": "enable", "revision": "x", "confirmed": False},
        {"action": "enable", "revision": "x", "confirmed": "true"},
    ],
)
async def test_every_change_needs_explicit_confirmation(learner, params):
    params["revision"] = (await _ok(LIST, {}))["revision"]
    res = await _call(UPDATE, params)
    assert not res.ok
    assert learner.is_enabled() is False


async def test_a_stale_revision_is_refused_and_nothing_changes(learner):
    learner.enable()
    _raise_workflow(learner)
    view = await _ok(LIST, {})
    item_id = view["items"][0]["id"]
    await _update("edit", view["revision"], id=item_id, variant="suggest")
    before = learner.path.read_text(encoding="utf-8")
    for action, extra in (("accept", {"id": item_id}), ("clear", {}), ("disable", {})):
        res = await _call(
            UPDATE,
            {"action": action, "confirmed": True, "revision": view["revision"], **extra},
        )
        assert not res.ok
        assert res.error is not None and res.error.code == "learning.stale_revision"
    assert learner.path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"action": "explode"}, "learning.invalid_params"),
        ({"action": ["accept"]}, "learning.invalid_params"),
        ({"action": {"accept": True}}, "learning.invalid_params"),
        ({"action": 1}, "learning.invalid_params"),
        ({"action": None}, "learning.invalid_params"),
        ({"action": "accept"}, "learning.invalid_params"),
        ({"action": "edit", "id": "ID"}, "learning.invalid_params"),
        ({"action": "accept", "id": "nope"}, "learning.not_found"),
        ({"action": "edit", "id": "ID", "variant": "anything I like"}, "learning.invalid_params"),
        ({"action": "accept", "id": "ID", "instruction": "free text"}, "learning.invalid_params"),
    ],
)
async def test_bad_updates_are_refused(learner, params, code):
    learner.enable()
    _raise_workflow(learner)
    view = await _ok(LIST, {})
    if params.get("id") == "ID":
        params["id"] = view["items"][0]["id"]
    res = await _call(UPDATE, {**params, "confirmed": True, "revision": view["revision"]})
    assert not res.ok and res.error is not None
    assert res.error.code == code
    assert [i["status"] for i in (await _ok(LIST, {}))["items"]] == ["pending"]


@pytest.mark.parametrize(
    "ctx",
    [
        _ctx(agent="token"),
        _ctx(agent="process"),
        _ctx(agent="window"),
        _ctx(agent="unbound"),
        _ctx(via=None),
    ],
    ids=["token", "process", "window", "unbound", "unproved"],
)
async def test_agents_and_unproved_connections_are_refused(learner, ctx):
    learner.enable()
    _raise_workflow(learner)
    revision = learner.view()["revision"]
    for method, params in (
        (LIST, {}),
        (UPDATE, {"action": "disable", "confirmed": True, "revision": revision}),
        (UPDATE, {"action": "clear", "confirmed": True, "revision": revision}),
    ):
        res = await _call(method, params, ctx)
        assert not res.ok and res.error is not None
        assert res.error.code == "learning.operator_required"
    assert learner.is_enabled() is True and learner.items()


async def test_a_channel_cannot_reach_it(learner):
    res = await _call(LIST, {}, _ctx(surface=ConnectionSurface.CHANNEL))
    assert not res.ok


def test_paired_devices_read_with_a_session_and_sign_changes():
    for via in ("device", "device_session"):
        assert device_method_class(LIST, via) == "session"
        assert device_method_class(UPDATE, via) == "signed"


def test_methods_have_wire_contracts():
    from agentos.gateway.contract.table import load_table

    specs = load_table().specs
    assert LIST in specs and UPDATE in specs
