"""``work.change.*`` through the real dispatcher, and a gateway that makes no changes.

The service, the stores, the bindings of a connection and the signatures of a
paired browser are the real ones. GitHub and the model are stand-ins, and so is
the repository a change would be read from.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient
from structlog.testing import capture_logs

from agentos.gateway import work_wiring
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import get_agent_surface
from agentos.gateway.app import create_gateway_app
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AuthConfig, GatewayConfig
from agentos.gateway.http_rpc import HTTP_RPC_METHODS
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.work_wiring import WorkService
from agentos.session.storage import SessionStorage
from tests.fakes.fake_github import FakeGitHub
from tests.test_gateway.test_rpc_trading import stack  # noqa: F401
from tests.test_gateway.test_webauthn_signed_requests import Browser
from tests.test_gateway.test_work_service import (  # noqa: F401
    AGENT,
    ALICE,
    MALLORY,
    Gateway,
    _config,
    _which,
    home,
    nothing_left_open,
)
from tests.test_work.git_rig import nowhere
from tests.test_work.test_work_change_store import PREPARED

FORM = "@helper-bot change: say which port"
CHANGE = {"enabled": True, "allowed_users": [{"id": ALICE}], "check_command": ["make", "test"]}
READS = ("work.change.get", "work.change.diff")
WRITES = ("work.change.approve", "work.change.revise", "work.change.discard")
SECRET = "words of the diff"


class Repository:
    """What ``agentos.work.repository`` will be to this module."""

    def __init__(self, patch: bytes | Exception) -> None:
        self.patch, self.asked = patch, []

    async def file_patch(
        self, parent_sha: str, commit_sha: str, path: str, *, old_path: str | None = None
    ) -> bytes:
        self.asked.append((parent_sha, commit_sha, path, old_path))
        if isinstance(self.patch, Exception):
            raise self.patch
        return self.patch


class Desk:
    """A gateway's service with changes switched on by the test, and one ticket."""

    def __init__(self, config: GatewayConfig, storage: SessionStorage, available: bool) -> None:
        self.config, self.hub = config, FakeGitHub()
        self.frames: list[tuple[str, dict[str, Any]]] = []
        self.service = WorkService(
            config,
            storage=storage,
            session_manager=None,
            task_runtime=None,
            broadcast=self._broadcast,
            runner=self.hub.run,
            clock=self.hub.now_ms,
            which=_which,
            changes_available=available,
            repository=nowhere(Path(config.state_dir)),
        )

    async def _broadcast(self, name: str, payload: dict[str, Any]) -> None:
        self.frames.append((name, payload))

    async def ready(self) -> dict[str, Any]:
        """Alice asked for a change and a run has finished one; it as the owner reads it."""
        service = self.service
        await service.poll_once()
        self.hub.say(7, ALICE, FORM)
        await service.poll_once()
        (ticket,) = await service.store.tickets(limit=5)
        self.ticket_id = ticket["ticket_id"]
        await self.write(1)
        return (await call("work.change.get", self.named())).payload["change"]

    async def write(self, attempt: int) -> None:
        """What the run for a change will do: claim the ticket and hand in the result."""
        now = self.hub.now_ms()
        store, people = self.service.store, {ALICE}
        await store.claim_run(self.ticket_id, allowed_ids=people, change_ids=people, now_ms=now)
        done = await self.service.change_store.ready(self.ticket_id, attempt, PREPARED, now_ms=now)
        assert done == "ready"

    def named(self, **more: Any) -> dict[str, Any]:
        return {"ticketId": self.ticket_id, "attempt": 1, **more}


def approval(change: dict[str, Any], **other: Any) -> dict[str, Any]:
    named = {"ticketId": change["ticketId"], "attempt": change["attempt"]}
    terms = {"commit": change["commit"], "approvalDigest": change["approvalDigest"]}
    return {**named, **terms, **other}


def access(kind: str) -> AccessContext:
    """The connection a client gets that presents what *kind* has, by the real rules."""
    surface = get_agent_surface()
    surface.set_operator_secret("desktop-secret")
    auth: dict[str, Any] = {}
    if kind == "token":
        auth = {"agentToken": surface.mint_token("agent:helper:main", "helper")}
    if kind == "owner":
        auth = {"operatorSecret": "desktop-secret"}
    if kind == "unlocked browser":
        auth = {"operatorProof": surface.redeem_unlock_nonce(surface.mint_unlock_nonce()[0])}
    base = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=False, agent=None
    )
    if kind == "window":
        with surface.exec_window("agent:helper:main"):
            return surface.attach(base, auth)
    return surface.attach(base, auth, agent_process=kind == "process")


async def call(method: str, params: Any = None, kind: str = "owner") -> Any:
    ctx = RpcContext(conn_id="c1", access=access(kind))
    return await get_dispatcher().dispatch("r1", method, params, ctx)


@pytest.fixture(autouse=True)
def _surface() -> Any:
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()


@pytest.fixture
async def desk(tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[Desk]:
    storage = SessionStorage(str(tmp_path / "sessions.db"))
    await storage.connect()
    config = _config(tmp_path, work={"change": CHANGE})
    desk = Desk(config, storage, getattr(request, "param", True))
    work_wiring.set_work_service(desk.service)
    yield desk
    work_wiring.set_work_service(None)
    await desk.service.close()
    await storage.close()


# ── who ──────────────────────────────────────────────────────────────────────


async def test_agents_and_unproved_connections_decide_nothing(desk: Desk) -> None:
    change = await desk.ready()
    params = {**approval(change), "note": "x", "path": "README.md"}
    desk.service.repository = Repository(b"+x\n")
    before = await desk.service.change_store.get(desk.ticket_id)
    for kind in ("token", "process", "window", "locked browser"):
        for method in WRITES:
            answer = await call(method, params, kind)
            assert answer.error is not None, (kind, method)
            assert answer.error.code == "work.operator_required", (kind, method)
    # The console on this machine reads before it is unlocked, as it does `work.tickets`.
    for kind in ("token", "process", "window"):
        for method in READS:
            assert (await call(method, params, kind)).error.code == "work.operator_required"
    for kind in ("locked browser", "unlocked browser", "owner"):
        for method in READS:
            assert (await call(method, params, kind)).error is None, (kind, method)
    assert await desk.service.change_store.get(desk.ticket_id) == before
    # Unlocked, the same browser is the owner.
    assert (await call("work.change.approve", params, "unlocked browser")).payload["approved"]


async def test_a_paired_browser_signs_what_publishes_or_starts_something(
    desk: Desk,
    stack: dict[str, Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    change = await desk.ready()
    browser = Browser(stack, tmp_path)
    try:
        dispatch = get_dispatcher().dispatch
        for method, params in (
            ("work.change.approve", approval(change)),
            ("work.change.revise", desk.named(note="x")),
        ):
            answer = await dispatch("r1", method, params, browser.ctx)
            assert answer.error.code == "device.signature_required", method
        nameless = {key: value for key, value in approval(change).items() if key != "commit"}
        del nameless["approvalDigest"]
        unsaid = browser.envelope("work.change.approve", nameless)
        answer = await dispatch("r1", "work.change.approve", unsaid, browser.ctx)
        assert answer.error.code == "device.signature_invalid"

        signed = browser.envelope("work.change.approve", approval(change))
        answer = await dispatch("r1", "work.change.approve", signed, browser.ctx)
        assert answer.payload["approved"] is True
        row = await desk.service.change_store.get(desk.ticket_id)
        assert row["approved_by"] == "device_session"
        (audit,) = stack["service"].ledger.list_approvals()
        assert (audit["subject_kind"], audit["subject_id"], audit["digest"]) == (
            "ticket",
            desk.ticket_id,
            change["approvalDigest"],
        )
        # Discarding needs none: it only takes away.
        answer = await dispatch("r1", "work.change.discard", desk.named(), browser.ctx)
        assert (answer.error.code, answer.error.details) == (
            "work.change_not_ready",
            {"state": "approved"},
        )
    finally:
        browser.registry.reset()


def test_none_of_it_is_reachable_over_http() -> None:
    token = "an-http-rpc-test-token-0123456789abcdef"
    config = GatewayConfig(auth=AuthConfig(mode="token", token=token))
    client = TestClient(
        create_gateway_app(config), client=("127.0.0.1", 50000), base_url="http://127.0.0.1"
    )
    for method in (*READS, *WRITES):
        assert method not in HTTP_RPC_METHODS
        body = {"id": "x", "method": method, "params": {}}
        headers = {"Authorization": f"Bearer {token}"}
        assert client.post("/api/v1/rpc", json=body, headers=headers).status_code == 403


# ── reading ──────────────────────────────────────────────────────────────────


async def test_the_owner_reads_everything_the_approval_covers(desk: Desk) -> None:
    change = await desk.ready()
    row = await desk.service.change_store.get(desk.ticket_id)
    assert change == {
        "ticketId": desk.ticket_id,
        "attempt": 1,
        "latestAttempt": 1,
        "state": "ready",
        "stateReason": None,
        "repo": "acme/site",
        "number": 7,
        "baseBranch": "main",
        "baseSha": "b" * 40,
        "parentSha": "b" * 40,
        "commit": "c" * 40,
        "head": {"owner": "helper-bot", "repo": None, "branch": "agentos/issue-7-t1"},
        "pull": None,
        "title": "Say which port",
        "body": "It says which port.",
        "reply": "Done.",
        "commitMessage": "Say which port",
        "summary": "I changed README.md.",
        "note": None,
        "files": [
            {
                "path": "README.md",
                "oldPath": None,
                "status": "modified",
                "added": 2,
                "removed": 1,
                "flags": [],
            }
        ],
        "linesAdded": 2,
        "linesRemoved": 1,
        "checks": {
            "state": "failed",
            "command": ["make", "test"],
            "exitCode": 1,
            "durationMs": 6,
            "output": "1 failed",
            "outputCut": False,
            "startedAt": 5,
        },
        "approvalDigest": row["digest"],
        "approvedAt": None,
        "pushedAt": None,
        "createdAt": row["created_at_ms"],
        "updatedAt": row["updated_at_ms"],
    }
    (ticket,) = (await call("work.tickets")).payload["tickets"]
    assert ticket["change"] == {"attempt": 1, "state": "ready"}
    assert (ticket["stage"], ticket["stageReason"]) == ("needs_you", "change_ready")


async def test_a_ticket_without_a_change_and_no_ticket_at_all(desk: Desk) -> None:
    await desk.ready()
    desk.hub.say(8, ALICE, "@helper-bot where?")
    await desk.service.poll_once()
    newest = (await call("work.tickets")).payload["tickets"][0]
    assert newest["change"] is None
    answer = await call("work.change.get", {"ticketId": newest["ticketId"]})
    assert answer.payload == {"change": None}
    assert (await call("work.change.get", desk.named(attempt=2))).payload == {"change": None}
    assert (await call("work.change.get", {"ticketId": "nope"})).error.code == "work.not_found"


@pytest.mark.parametrize(
    "wrong",
    [
        {"ticketId": ""},
        {"attempt": 0},
        {"attempt": True},
        {"attempt": "1"},
        {"attempt": 2**63},
        {"note": ""},
    ],
)
async def test_params_that_make_no_sense_are_refused(desk: Desk, wrong: dict[str, Any]) -> None:
    change = await desk.ready()
    for method in ("work.change.revise", *(WRITES if "note" not in wrong else ())):
        params = {**approval(change), "note": "x", **wrong}
        assert (await call(method, params)).error.code == "INVALID_REQUEST", method
    for note in (" \n ", "x" * 4_001):
        assert (await call("work.change.revise", desk.named(note=note))).error is not None
    assert (await call("work.change.get", desk.named())).payload["change"]["state"] == "ready"


async def test_a_file_is_shown_whole_with_bytes_that_are_no_text_escaped(desk: Desk) -> None:
    await desk.ready()
    whole = b"@@ -1 +1,2 @@\n-a\r\n+caf\xe9\n+" + "ø".encode() * 200_000 + b"\n"
    desk.service.repository = Repository(whole)
    answer = (await call("work.change.diff", desk.named(path="README.md"))).payload
    assert desk.service.repository.asked == [("b" * 40, "c" * 40, "README.md", None)]
    assert answer["totalBytes"] == len(whole)
    assert answer["text"].startswith("@@ -1 +1,2 @@\n-a\r\n+caf⟦E9⟧\n+ø")
    assert answer["text"].count("ø") == 200_000
    for other in (desk.named(path="setup.py"), desk.named(path="README.md", attempt=2)):
        assert (await call("work.change.diff", other)).error.code == "work.not_found"
    assert len(desk.service.repository.asked) == 1


async def test_lines_that_are_not_kept_are_those_of_the_version_that_was_asked_for(
    desk: Desk,
) -> None:
    """An old link leads to the first one, while two later ones are kept."""
    await desk.ready()
    for attempt in (1, 2):
        await call("work.change.revise", desk.named(attempt=attempt, note="again"))
        await desk.write(attempt + 1)
    desk.service.repository = repository = Repository(b"@@ -1 +1 @@\n-a\n+b\n")
    desk.hub.tick(31 * 24 * 60 * 60)
    desk.hub.say(9, ALICE, "thanks")
    await desk.service.poll_once()
    named = {"ticketId": desk.ticket_id, "path": "README.md"}
    old, *kept = [
        await call("work.change.diff", {**named, "attempt": attempt}) for attempt in (1, 2, 3)
    ]
    assert (old.error.code, old.error.details) == ("UNAVAILABLE", {"reason": "not_kept"})
    assert [answer.error for answer in kept] == [None, None] and len(repository.asked) == 2


async def test_what_the_repository_says_goes_nowhere(desk: Desk) -> None:
    await desk.ready()
    params = desk.named(path="README.md")
    assert (await call("work.change.diff", params)).error.code == "UNAVAILABLE"
    desk.service.repository = Repository(RuntimeError(f"fatal: {SECRET}"))
    with capture_logs() as logs:
        answer = await call("work.change.diff", params)
    assert answer.error.code == "UNAVAILABLE"
    assert [line["error"] for line in logs if line["event"] == "work.patch_not_read"] == [
        "RuntimeError"
    ]
    assert SECRET not in answer.model_dump_json() + repr(logs)


# ── deciding ─────────────────────────────────────────────────────────────────


async def test_an_approval_fits_the_change_that_was_read_and_no_other(desk: Desk) -> None:
    change = await desk.ready()
    for wrong, code in (
        ({"commit": "d" * 40}, "work.change_terms_changed"),
        ({"approvalDigest": "0" * 64}, "work.change_terms_changed"),
        ({"attempt": 2}, "work.not_found"),
        ({"ticketId": "nope"}, "work.not_found"),
        ({"approvalDigest": None}, "INVALID_REQUEST"),
    ):
        assert (await call("work.change.approve", approval(change, **wrong))).error.code == code

    answer = (await call("work.change.approve", approval(change))).payload
    assert (answer["approved"], answer["change"]["state"]) == (True, "approved")
    assert (answer["ticket"]["stage"], answer["ticket"]["change"]) == (
        "replying",
        {"attempt": 1, "state": "approved"},
    )
    assert answer["change"]["approvalDigest"] is None
    again = (await call("work.change.approve", approval(change))).payload
    assert again == {**answer, "approved": False}


async def test_a_row_changed_behind_the_gateway_offers_nothing_to_approve(desk: Desk) -> None:
    change = await desk.ready()
    async with desk.service.store._storage.transaction() as conn:
        await conn.execute("UPDATE work_changes SET title = 'Something else'")
    assert (await call("work.change.get", desk.named())).payload["change"]["approvalDigest"] is None
    answer = await call("work.change.approve", approval(change))
    assert answer.error.code == "work.change_terms_changed"


async def test_a_note_voids_the_approval_that_was_on_its_way(desk: Desk) -> None:
    change = await desk.ready()
    answer = (await call("work.change.revise", desk.named(note="shorter, please"))).payload
    assert (answer["ticket"]["stage"], answer["ticket"]["change"]["state"]) == (
        "queued",
        "superseded",
    )
    late = await call("work.change.approve", approval(change))
    assert (late.error.code, late.error.details) == (
        "work.change_not_ready",
        {"state": "superseded"},
    )
    await desk.write(2)
    newer = (await call("work.change.get", desk.named(attempt=None))).payload["change"]
    assert (newer["attempt"], newer["note"]) == (2, "shorter, please")
    old = (await call("work.change.get", desk.named())).payload["change"]
    assert (old["latestAttempt"], old["note"]) == (2, None)
    (event, _asked) = (await call("work.events")).payload["events"]
    assert (event["reason"], event["actorId"], event["excerpt"]) == (
        "owner_note",
        None,
        "shorter, please",
    )


async def test_a_discard_works_while_changes_are_held(desk: Desk) -> None:
    change = await desk.ready()
    desk.config.workspace_strict = False
    for method, params in (
        ("work.change.approve", approval(change)),
        ("work.change.revise", desk.named(note="x")),
    ):
        held = (await call(method, params)).error
        assert (held.code, held.details) == (
            "work.change_held",
            {"reason": "workspace_not_strict"},
        )
    answer = (await call("work.change.discard", desk.named())).payload
    assert (answer["discarded"], answer["change"]["state"]) == (True, "discarded")
    assert (answer["ticket"]["stage"], answer["ticket"]["stageReason"]) == (
        "answered",
        "change_discarded",
    )
    assert (await call("work.change.discard", desk.named())).payload["discarded"] is False


@pytest.mark.parametrize("what", ["approve", "revise", "discard"])
async def test_a_change_of_another_repository_can_only_be_discarded(
    desk: Desk, tmp_path: Path, what: str
) -> None:
    """The owner names another repository while a change of the first one waits."""
    change = await desk.ready()
    storage = desk.service.store._storage
    config = _config(tmp_path, github={"repo": "acme/other"}, work={"change": CHANGE})
    after = Desk(config, storage, True)
    work_wiring.set_work_service(after.service)
    assert after.service.change_hold() is None
    before = (await call("work.tickets")).payload
    params = {
        "approve": approval(change),
        "revise": desk.named(note="shorter"),
        "discard": desk.named(),
    }[what]
    answer = await call(f"work.change.{what}", params)
    if what == "discard":
        assert answer.payload["discarded"] is True
        return
    assert (answer.error.code, answer.error.details) == (
        "work.change_held",
        {"reason": "repository_changed"},
    )
    assert (await call("work.tickets")).payload == before
    assert (await call("work.change.get", desk.named())).payload["change"] == change
    # Capital letters do not make another repository.
    same = _config(tmp_path, github={"repo": "Acme/Site"}, work={"change": CHANGE})
    work_wiring.set_work_service(Desk(same, storage, True).service)
    assert (await call(f"work.change.{what}", params)).error is None


async def test_the_owner_learns_that_a_commit_is_public_whatever_follows(desk: Desk) -> None:
    """It was pushed, the pull request was refused, and the owner discards the change."""
    change = await desk.ready()
    assert change["pushedAt"] is None
    await call("work.change.approve", approval(change))
    store, now = desk.service.change_store, desk.hub.now_ms()
    assert await store.note_pushed(desk.ticket_id, 1, head_repo="site", now_ms=now)
    await store.refuse_publish(desk.ticket_id, 1, "publish_refused", now_ms=now + 5)
    seen = (await call("work.change.get", desk.named())).payload["change"]
    assert (seen["state"], seen["stateReason"], seen["pushedAt"]) == (
        "ready",
        "publish_refused",
        now,
    )
    gone = (await call("work.change.discard", desk.named())).payload["change"]
    assert (gone["state"], gone["pushedAt"]) == ("discarded", now)


async def test_of_an_approval_and_a_discard_at_once_one_is_refused(desk: Desk) -> None:
    change = await desk.ready()
    answers = await asyncio.gather(
        call("work.change.approve", approval(change)), call("work.change.discard", desk.named())
    )
    (refused,) = [answer.error for answer in answers if answer.error is not None]
    assert refused.code == "work.change_not_ready"
    state = (await call("work.change.get", desk.named())).payload["change"]["state"]
    assert refused.details == {"state": state}


async def test_the_event_names_the_parts_and_nothing_else(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work_wiring, "DEBOUNCE_S", 0.0)

    async def told(method: str, params: dict[str, Any]) -> list[str]:
        desk.service._changes.close()
        desk.service._changes._reasons.clear()
        desk.frames.clear()
        assert (await call(method, params)).error is None
        for _ in range(5):
            await asyncio.sleep(0)
        assert "please" not in repr(desk.frames)
        assert all(
            name == "work.changed" and set(said) == {"reasons"} for name, said in desk.frames
        )
        return sorted({reason for _name, said in desk.frames for reason in said["reasons"]})

    change = await desk.ready()
    assert await told("work.change.get", desk.named()) == []
    note = desk.named(note="shorter, please")
    assert await told("work.change.revise", note) == ["changes", "events", "tickets"]
    await desk.write(2)
    second = (await call("work.change.get", desk.named(attempt=2))).payload["change"]
    assert await told("work.change.approve", approval(second)) == ["changes", "tickets"]
    assert await told("work.change.approve", approval(second)) == []
    assert await told("work.stop", {"ticketId": change["ticketId"]}) == ["changes", "tickets"]
    after = (await call("work.change.get", desk.named(attempt=2))).payload["change"]
    assert after["state"] == "discarded"


async def test_a_request_read_from_github_tells_that_a_change_moved(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work_wiring, "DEBOUNCE_S", 0.0)
    await desk.ready()

    async def read(text: str) -> set[str]:
        desk.service._changes.close()
        desk.service._changes._reasons.clear()
        desk.frames.clear()
        desk.hub.say(7, ALICE, text)
        await desk.service.poll_once()
        for _ in range(5):
            await asyncio.sleep(0)
        return {reason for _name, said in desk.frames for reason in said["reasons"]}

    assert await read("@helper-bot where?") == {"events", "tickets"}
    assert await read(FORM) == {"changes", "events", "tickets"}


# ── a gateway that makes no changes ──────────────────────────────────────────


@pytest.mark.parametrize("desk", [False], indirect=True)
async def test_a_release_without_changes_lets_nothing_be_approved(desk: Desk) -> None:
    """A change that is there all the same, as another release made it."""
    await desk.service.poll_once()
    desk.hub.say(7, ALICE, FORM)
    await desk.service.poll_once()
    (ticket,) = await desk.service.store.tickets(limit=5)
    (event,) = await desk.service.store.events(limit=5)
    assert event["reason"] == "direct_mention"
    async with desk.service.store._storage.transaction() as conn:
        await conn.execute("UPDATE work_events SET reason = 'change_request'")
    desk.ticket_id = ticket["ticket_id"]
    await desk.write(1)
    change = (await call("work.change.get", desk.named())).payload["change"]
    for method, params in (
        ("work.change.approve", approval(change)),
        ("work.change.revise", desk.named(note="x")),
    ):
        held = (await call(method, params)).error
        assert (held.code, held.details) == ("work.change_held", {"reason": "not_available"})
    assert (await call("work.change.get", desk.named())).payload["change"] == change


@pytest.mark.parametrize(
    ("setup", "available", "status"),
    [
        ({}, True, {"state": "off", "reason": "disabled"}),
        ({"change": CHANGE}, False, {"state": "blocked", "reason": "not_available"}),
        (
            {"change": CHANGE, "enabled": False},
            False,
            {"state": "blocked", "reason": "not_available"},
        ),
        ({"change": CHANGE}, True, {"state": "ready", "reason": None}),
        ({"change": CHANGE, "enabled": False}, True, {"state": "off", "reason": "disabled"}),
        (
            {"change": CHANGE, "agent_id": "main"},
            True,
            {"state": "blocked", "reason": "agent_is_main"},
        ),
        (
            {"change": {**CHANGE, "check_command": []}},
            True,
            {"state": "blocked", "reason": "check_command_missing"},
        ),
    ],
)
async def test_the_status_says_whether_changes_can_be_asked_for(
    tmp_path: Path, setup: dict[str, Any], available: bool, status: dict[str, Any]
) -> None:
    storage = SessionStorage(str(tmp_path / "sessions.db"))
    await storage.connect()
    try:
        desk = Desk(_config(tmp_path, work=setup), storage, available)
        work_wiring.set_work_service(desk.service)
        assert (await call("work.status")).payload["change"] == status
    finally:
        work_wiring.set_work_service(None)
        await storage.close()


async def _conversation(path: Path, change: dict[str, Any] | None) -> dict[str, Any]:
    """What a gateway stored, posted and showed for one conversation full of requests."""
    path.mkdir()
    config = _config(path, work={} if change is None else {"change": change})
    gateway = await Gateway(config, FakeGitHub(), path / "sessions.db").open()
    try:
        ids = iter(f"t{number}" for number in range(1, 99))
        gateway.service.store._new_id = lambda: next(ids)
        await gateway.settle()
        gateway.hub.thread(9, pull=True)
        for number, user, text in (
            (7, ALICE, FORM),
            (7, MALLORY, FORM),
            (7, ALICE, "@helper-bot, change: and the host"),
            (8, ALICE, "@helper-bot where is it?"),
            (9, ALICE, FORM),
        ):
            gateway.hub.say(number, user, text)
        await gateway.settle()
        gateway.hub.say(7, ALICE, FORM)
        gateway.hub.say(8, ALICE, "thanks")
        await gateway.settle()
        rows = {}
        for table in ("work_events", "work_tickets", "work_replies", "work_changes"):
            async with gateway.storage.conn.execute(f"SELECT * FROM {table} ORDER BY rowid") as cur:
                rows[table] = [tuple(row) for row in await cur.fetchall()]
        status = (await call("work.status")).payload
        return {
            **rows,
            "replies": [gateway.replies(number) for number in (7, 8, 9)],
            "messages": gateway.messages,
            "tools": [sorted(ctx.allowed_tools) for ctx in gateway.contexts],
            "status": {key: value for key, value in status.items() if key != "change"},
        }
    finally:
        await gateway.close()


async def test_a_table_that_is_switched_off_changes_nothing(tmp_path: Path) -> None:
    without = await _conversation(tmp_path / "without", None)
    off = {**CHANGE, "enabled": False, "max_runs_per_day": 1}
    configured = await _conversation(tmp_path / "with", off)
    assert len(without["work_events"]) == 7 and len(without["messages"]) == 4
    assert without["work_changes"] == []
    assert configured == without


# ── the setting ──────────────────────────────────────────────────────────────


def test_the_table_is_written_only_once_it_says_something(tmp_path: Path) -> None:
    import tomllib

    from agentos.gateway.config_persist import persist_config

    config = _config(tmp_path)
    config.config_path = str(tmp_path / "cfg.toml")
    persist_config(config)
    written = tomllib.loads(Path(config.config_path).read_text(encoding="utf-8"))
    assert "github" in written["work"] and "change" not in written["work"]

    config.work.change.max_diff_kb = 128
    persist_config(config)
    written = tomllib.loads(Path(config.config_path).read_text(encoding="utf-8"))
    assert written["work"]["change"]["max_diff_kb"] == 128
    assert json.loads(GatewayConfig(**{"work": written["work"]}).work.change.model_dump_json()) == (
        config.work.change.model_dump()
    )


async def test_an_edit_of_the_table_needs_a_restart(desk: Desk) -> None:
    assert desk.service.hold_reason() is None
    desk.config.work.change.allowed_users = []
    assert desk.service.hold_reason() == "restart_needed"
    assert desk.service.settings.change.allowed_ids == {ALICE}
