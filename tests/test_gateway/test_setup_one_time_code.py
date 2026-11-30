"""The one-time code for approving a setup proposal on a channel without buttons.

The code is minted by an operator-only RPC (the console shows it), typed back as
``/approve-setup <id> <code>`` in a direct message, and never sent over a channel.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import setup_channels as sc
from agentos.gateway import setup_proposals as sp
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.rpc import RpcContext, get_dispatcher
from tests.test_channels.setup_dispatch import FakeChannel, drive, message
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


ADMITTED = (EMAIL_APPROVER, "second@example.com", "intern@example.com")


async def _type(
    rig: Rig,
    text: str,
    *,
    sender: str = EMAIL_APPROVER,
    group: bool | None = False,
    **metadata: Any,
) -> str | None:
    """Deliver *text* through the real dispatch loop; the reply, or ``None`` if there was none.

    The turn runner, session store and slash commands are tripwires (see ``setup_dispatch``).
    """
    channel = FakeChannel("mail", ADMITTED)
    await drive(channel, [message(sender, text, group=group, **metadata)])
    assert len(channel.sent) <= 1
    return channel.replies[0] if channel.sent else None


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

    assert reply is None  # not told anything, and the message went no further
    assert (await rig.service.get(view["id"]))["status"] == "pending"
    assert await _type(rig, f"/approve-setup {view['id']} {code}") == (
        "Approved. The changes were applied."
    )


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


async def test_a_button_channel_takes_no_code_even_from_its_own_approver(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)

    reply = await rig.approvals.handle_command(
        "slack",
        sender_id="U0APPROVER",
        is_dm=True,
        admitted=True,
        text=f"/approve-setup {view['id']} {code}",
    )

    assert reply == "This channel approves with the buttons on the card, not with a code."
    assert (await rig.service.get(view["id"]))["status"] == "pending"


@pytest.mark.parametrize(
    "template",
    [
        "Hi!\n/approve-setup {id} {code}",  # second line
        "/approve-setup {id} {code}\nthanks",  # trailing line
        "/approve-setup {id} {code} please",  # trailing text
        "/approve-setup sp_0000000000000000 {code}",  # an id that is not the proposal's
        "/approve-setup sp_zz {code}",  # a mistyped id
        "ok so /approve-setup {id} {code}",  # not at the start
    ],
    ids=["second-line", "trailing-line", "trailing-text", "other-id", "typo-id", "mid-sentence"],
)
async def test_anything_but_the_exact_command_is_swallowed_and_spends_the_code(
    rig: Rig, template: str
) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)

    reply = await _type(rig, template.format(id=view["id"], code=code))
    after = await _type(rig, f"/approve-setup {view['id']} {code}")

    assert reply is not None and reply != "Approved. The changes were applied."
    # Whatever it said, the code is spent: it was typed somewhere it should not have been.
    assert after == "That code is not valid. Get a new one in the console."
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_a_message_with_no_is_group_flag_is_not_a_direct_message(rig: Rig) -> None:
    view = await rig.file()
    code = await _mint_for_mail(rig, view)

    reply = await _type(rig, f"/approve-setup {view['id']} {code}", group=None)
    after = await _type(rig, f"/approve-setup {view['id']} {code}")

    assert reply is not None and "direct message" in reply
    assert after == "That code is not valid. Get a new one in the console."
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
        assert res.error.details["channels"] == []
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
        rig, f"/approve-setup {view['id']} whatever", sender="intern@example.com", group=True
    )

    assert reply is None
    assert await _type(rig, f"/approve-setup {view['id']} {code}") == (
        "Approved. The changes were applied."
    )


async def test_a_code_is_bound_to_the_only_approver_unless_asked_otherwise(rig: Rig) -> None:
    view = await rig.file()

    minted = await rig.approvals.mint_code(view["id"], channel="mail")

    assert minted["approver"] == EMAIL_APPROVER
    entry = rig.approvals.codes._entries[view["id"]]
    assert entry.approver == EMAIL_APPROVER


async def test_with_several_approvers_the_console_must_say_whose_code_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = await Rig.create(
        tmp_path, monkeypatch, email_approvers=[EMAIL_APPROVER, "second@example.com"]
    )
    try:
        view = await rig.file()

        with pytest.raises(sp.SetupProposalError) as refused:
            await rig.approvals.mint_code(view["id"], channel="mail")

        assert refused.value.code == "approver_required"
        assert refused.value.details["approvers"] == [EMAIL_APPROVER, "second@example.com"]
        assert rig.approvals.codes._entries == {}
    finally:
        await rig.close()


async def test_only_an_email_entry_can_be_minted_a_code(rig: Rig) -> None:
    view = await rig.file()

    for channel in ("telegram", "slack", "discord"):
        with pytest.raises(sp.SetupProposalError) as refused:
            await rig.approvals.mint_code(view["id"], channel=channel)
        assert refused.value.code == "no_approvers"
    assert rig.approvals.codes._entries == {}


async def test_the_console_lists_the_code_channels_and_their_approvers(
    rig: Rig, installed: None
) -> None:
    res = await get_dispatcher().dispatch("r2", "setup.approvers.list", {}, _ctx(rig))

    assert res.ok is True, res.error
    assert res.payload == {
        "codeChannels": [{"channel": "mail", "approvers": [EMAIL_APPROVER]}]
    }


async def test_an_agent_cannot_list_the_approvers(rig: Rig, installed: None) -> None:
    ctx = _ctx(rig, AgentBinding(via="token", agent_id="main", session_key="agent:main:c"))
    res = await get_dispatcher().dispatch("r2", "setup.approvers.list", {}, ctx)
    assert res.ok is False and res.error.code == "setup.operator_required"
