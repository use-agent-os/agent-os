"""The one-time code for approving a setup proposal on a channel without buttons.

The code is minted by an operator-only RPC (the console shows it), typed back as
``/approve-setup <id> <code>`` in a direct message, and never sent over a channel.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agentos.channels.types import IncomingMessage
from agentos.gateway import setup_channels as sc
from agentos.gateway import setup_proposals as sp
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.channel_dispatch import _answer_setup_code_command
from agentos.gateway.routing import build_channel_route_envelope
from agentos.gateway.rpc import RpcContext, get_dispatcher
from tests.test_channels.setup_rig import EMAIL_APPROVER, Rig

PID = "sp_0123456789abcdef"
HASH = "cd" * 32


class _Clock:
    def __init__(self) -> None:
        self.now = 1_750_000_000_000

    def __call__(self) -> int:
        return self.now


# ── The store ────────────────────────────────────────────────────────────────


def _store() -> tuple[sc.SetupCodeStore, _Clock]:
    clock = _Clock()
    return sc.SetupCodeStore(clock_ms=clock), clock


def _mint(store: sc.SetupCodeStore, clock: _Clock, **overrides: Any) -> str:
    args: dict[str, Any] = {
        "channel": "mail",
        "approver": None,
        "content_hash": HASH,
        "proposal_expires_at": clock.now + sp.PROPOSAL_TTL_MS,
    }
    args.update(overrides)
    code, _ = store.mint(PID, **args)
    return code


def _verify(store: sc.SetupCodeStore, code: str, **overrides: Any) -> str:
    args: dict[str, Any] = {"channel": "mail", "sender": EMAIL_APPROVER, "content_hash": HASH}
    args.update(overrides)
    return store.verify(PID, code=code, **args)


def test_a_code_is_eight_unambiguous_characters_and_only_its_hash_is_kept() -> None:
    store, clock = _store()

    code = _mint(store, clock)

    assert len(code) == 9 and code[4] == "-"  # ABCD-EFGH
    assert not set(sc.normalize_code(code)) & set("01OI")
    entry = store._entries[PID]
    raw = sc.normalize_code(code)
    assert raw not in repr(vars(entry)) and raw not in repr(store.__dict__)
    assert len(entry.digest) == 64  # sha256 hex of a salted value
    assert entry.digest != sc._digest(b"", PID, "mail", raw)  # the salt is per code


def test_two_codes_for_the_same_proposal_differ_and_the_old_one_stops_working() -> None:
    store, clock = _store()
    first = _mint(store, clock)
    second = _mint(store, clock)

    assert first != second
    assert _verify(store, first) == "bad"
    assert _verify(store, second) == "ok"


def test_a_code_works_once() -> None:
    store, clock = _store()
    code = _mint(store, clock)

    assert _verify(store, code) == "ok"
    assert _verify(store, code) == "no_code"


@pytest.mark.parametrize("typed", ["{}", "{} ", "{}".lower(), "{}".replace("-", " ")])
def test_case_dashes_and_spaces_do_not_matter(typed: str) -> None:
    store, clock = _store()
    code = _mint(store, clock)

    assert _verify(store, typed.format(code)) == "ok"


def test_five_wrong_tries_lock_the_code_even_for_the_right_one() -> None:
    store, clock = _store()
    code = _mint(store, clock)

    assert [_verify(store, "AAAA-AAAA") for _ in range(sc.CODE_MAX_ATTEMPTS)] == [
        "bad"
    ] * sc.CODE_MAX_ATTEMPTS
    assert _verify(store, code) in {"locked", "no_code"}


def test_a_code_expires_after_its_ttl() -> None:
    store, clock = _store()
    code = _mint(store, clock)
    clock.now += sc.CODE_TTL_MS

    assert _verify(store, code) == "locked"


def test_a_code_never_outlives_its_proposal() -> None:
    store, clock = _store()
    _, expires_at = store.mint(
        PID,
        channel="mail",
        approver=None,
        content_hash=HASH,
        proposal_expires_at=clock.now + 1000,
    )

    assert expires_at == clock.now + 1000


def test_a_code_for_one_channel_is_refused_on_another() -> None:
    store, clock = _store()
    code = _mint(store, clock)

    assert _verify(store, code, channel="other-mail") == "bad"


def test_a_code_minted_for_one_approver_is_refused_for_another() -> None:
    store, clock = _store()
    code = _mint(store, clock, approver="boss@example.com")

    assert _verify(store, code, sender="intern@example.com") == "bad"


def test_a_code_is_refused_if_the_proposal_content_changed() -> None:
    store, clock = _store()
    code = _mint(store, clock)

    assert _verify(store, code, content_hash="ee" * 32) == "bad"


def test_only_three_codes_are_issued_per_proposal() -> None:
    store, clock = _store()
    for _ in range(sc.CODE_MAX_MINTS):
        _mint(store, clock)

    with pytest.raises(sp.SetupProposalError) as refused:
        _mint(store, clock)
    assert refused.value.code == "code_limit"


# ── The whole flow on an email channel ───────────────────────────────────────


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    rig = await Rig.create(tmp_path, monkeypatch)
    yield rig
    await rig.close()


class _Mail:
    name = "mail"
    supports_slash_commands = False

    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, message: Any) -> None:
        self.sent.append(message)


async def _type(
    rig: Rig, text: str, *, sender: str = EMAIL_APPROVER, group: bool = False
) -> str | None:
    """Deliver *text* to the email dispatcher hook; return the reply, or ``None`` if unhandled."""
    channel = _Mail()
    message = IncomingMessage(
        sender_id=sender, channel_id="thread-1", content=text, metadata={"is_group": group}
    )
    envelope = build_channel_route_envelope(
        message, session_key="agent:main:mail:direct:" + sender, session_prefix="mail"
    )
    handled = await _answer_setup_code_command(channel, message, envelope)
    if not handled:
        assert channel.sent == []
        return None
    [reply] = channel.sent
    return str(reply.content)


async def _mint_for_mail(rig: Rig, view: dict[str, Any], approver: str | None = None) -> str:
    result = await rig.approvals.mint_code(view["id"], channel="mail", approver=approver)
    return str(result["code"])


async def test_the_operator_code_approves_from_a_dm_and_the_proposal_is_applied(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)

    reply = await _type(rig, f"/approve-setup {view['id']} {code}")

    assert reply == "Approved. The changes were applied."
    stored = await rig.service.get(view["id"])
    assert stored["status"] == "applied"
    assert stored["decidedBy"]["surface"] == "channel_code"
    assert stored["decidedBy"]["channel"] == "mail"
    assert stored["decidedBy"]["senderId"] == EMAIL_APPROVER


async def test_a_code_is_never_sent_over_any_channel(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)
    await _type(rig, f"/approve-setup {view['id']} {code}")
    await rig.approvals.drain()

    wire = json.dumps(rig.http.calls) + json.dumps([m for _, m, _ in rig.sessions.messages])
    assert code not in wire and sc.normalize_code(code) not in wire


async def test_a_wrong_code_does_not_approve(rig: Rig) -> None:
    view = await rig.file()
    await _mint_for_mail(rig, view)

    reply = await _type(rig, f"/approve-setup {view['id']} AAAA-AAAA")

    assert reply == "That code is not valid. Get a new one in the console."
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_a_replayed_code_is_refused(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)
    await _type(rig, f"/approve-setup {view['id']} {code}")

    reply = await _type(rig, f"/approve-setup {view['id']} {code}")

    assert reply == "That setup proposal is already decided or expired."


async def test_after_five_wrong_tries_the_right_code_is_refused(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)
    for _ in range(sc.CODE_MAX_ATTEMPTS):
        await _type(rig, f"/approve-setup {view['id']} AAAA-AAAA")

    reply = await _type(rig, f"/approve-setup {view['id']} {code}")

    assert reply == "That code is not valid. Get a new one in the console."
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_an_expired_code_is_refused(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)
    rig.clock.now += sc.CODE_TTL_MS

    reply = await _type(rig, f"/approve-setup {view['id']} {code}")

    assert reply == "That code is used up, expired or locked. Get a new one in the console."
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_a_sender_who_is_not_an_approver_is_refused_even_with_the_code(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)

    reply = await _type(rig, f"/approve-setup {view['id']} {code}", sender="intern@example.com")

    assert reply == "You are not a setup approver for this bot."
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_a_code_minted_for_one_email_approver_is_refused_for_the_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = await Rig.create(
        tmp_path, monkeypatch, email_approvers=[EMAIL_APPROVER, "second@example.com"]
    )
    try:
        view = await rig.file()
        code = await _mint_for_mail(rig, view, approver=EMAIL_APPROVER)

        reply = await _type(rig, f"/approve-setup {view['id']} {code}", sender="second@example.com")

        assert reply == "That code is not valid. Get a new one in the console."
        assert (await rig.service.get(view["id"]))["status"] == "pending"
    finally:
        await rig.close()


async def test_a_code_typed_in_a_group_is_refused_and_voided(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)

    in_group = await _type(rig, f"/approve-setup {view['id']} {code}", group=True)
    after = await _type(rig, f"/approve-setup {view['id']} {code}")

    assert "direct message" in str(in_group)
    assert after == "That code is not valid. Get a new one in the console."
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_a_code_is_refused_on_another_channel_than_it_was_minted_for(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)

    reply = await rig.approvals.handle_command(
        "slack",
        sender_id="U0APPROVER",
        is_dm=True,
        admitted=True,
        text=f"/approve-setup {view['id']} {code}",
    )

    assert reply == "That code is not valid. Get a new one in the console."
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_the_command_only_counts_on_the_first_line_of_a_message(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)

    reply = await _type(rig, f"Hi!\n/approve-setup {view['id']} {code}")

    assert reply is None
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_the_code_outlives_neither_the_proposal_nor_a_decision_elsewhere(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)
    await rig.service.deny(
        view["id"], reason=None, decider=sp.Decider(conn_id="c", surface="control")
    )
    await rig.approvals.drain()

    reply = await _type(rig, f"/approve-setup {view['id']} {code}")

    assert reply == "That setup proposal is already decided or expired."


# ── The operator RPC that mints the code ─────────────────────────────────────


def _ctx(rig: Rig, binding: AgentBinding | None = None) -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True, agent=binding
    )
    return RpcContext(conn_id="conn-1", access=access, config=rig.cfg, agent_registry=rig.registry)


@pytest.fixture
def installed(rig: Rig):
    sp.set_setup_service(rig.service)
    yield
    sp.set_setup_service(None)


async def _call(ctx: RpcContext, params: dict[str, Any]):
    return await get_dispatcher().dispatch("r1", "setup.proposals.code", params, ctx)


async def test_the_operator_rpc_mints_a_code_for_a_channel(rig: Rig, installed: None) -> None:
    view = await rig.file()

    res = await _call(_ctx(rig), {"id": view["id"], "channel": "mail"})

    assert res.ok is True
    out = res.payload
    assert out["channel"] == "mail" and out["attempts"] == sc.CODE_MAX_ATTEMPTS
    assert out["command"] == f"/approve-setup {view['id']} {out['code']}"
    assert out["expiresAt"] == rig.clock.now + sc.CODE_TTL_MS


@pytest.mark.parametrize(
    "binding",
    [
        AgentBinding(via="token", agent_id="main", session_key="agent:main:x"),
        AgentBinding(via="process", session_key="agent:main:x"),
        AgentBinding(via="window", session_key="agent:main:x"),
    ],
    ids=["token", "process", "exec-window"],
)
async def test_an_agent_cannot_mint_a_code(
    rig: Rig, installed: None, binding: AgentBinding
) -> None:
    view = await rig.file()

    res = await _call(_ctx(rig, binding), {"id": view["id"], "channel": "mail"})

    assert res.ok is False and res.error.code == "setup.operator_required"
    assert rig.approvals.codes._entries == {}


async def test_a_code_cannot_be_minted_for_a_channel_without_approvers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, installed: None
) -> None:
    rig = await Rig.create(tmp_path, monkeypatch, email_approvers=[])
    try:
        sp.set_setup_service(rig.service)
        view = await rig.file()

        res = await _call(_ctx(rig), {"id": view["id"], "channel": "mail"})

        assert res.ok is False and res.error.code == "setup.no_approvers"
        assert res.error.details["channels"] == ["telegram", "slack", "discord"]
    finally:
        await rig.close()


async def test_a_code_cannot_be_minted_for_a_decided_proposal(rig: Rig, installed: None) -> None:
    view = await rig.file()
    await rig.service.deny(
        view["id"], reason=None, decider=sp.Decider(conn_id="c", surface="control")
    )

    res = await _call(_ctx(rig), {"id": view["id"], "channel": "mail"})

    assert res.ok is False and res.error.code == "setup.already_decided"


async def test_a_non_approver_typing_in_a_group_cannot_void_a_code(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)

    reply = await _type(
        rig, f"/approve-setup {view['id']} whatever", sender="x@example.com", group=True
    )

    assert reply == "Setup proposals can only be decided in a direct message with this bot."
    assert await _type(rig, f"/approve-setup {view['id']} {code}") == (
        "Approved. The changes were applied."
    )
