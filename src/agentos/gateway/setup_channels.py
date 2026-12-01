"""Decide setup proposals from chat channels, in a direct message, by a named approver.

Three parts, all additive to :mod:`agentos.gateway.setup_proposals`:

* :class:`SetupChannelApprovals` listens to the service's events. A new proposal
  becomes a card in the direct message of each ``setup_approvers`` entry of every
  channel that can show buttons; a decided or expired proposal closes those cards.
  It never posts to a group, a channel or a thread.
* ``handle_press`` takes a button press from an adapter and ``handle_command`` takes
  ``/approve-setup <id> <code>`` from the dispatcher. Both refuse unless the sender
  is an approver of that channel, admitted by it, and in a direct message; then they
  go through the same ``approve`` the console uses, so the hash, TTL and revision
  checks are the same.
* :class:`SetupCodeStore` holds the one-time codes for channels without buttons. A
  code is minted by an operator RPC (the console shows it) and never sent over a channel.

A press is authenticated by the platform, which tells the adapter who pressed (the
adapter's own callback verification). Nothing here trusts a message's text: a free-text
"yes" is not a decision, and an agent's turn has no way to reach these entry points.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from agentos.channels._setup_cards import APPROVE, DENY, parse_button_token
from agentos.gateway.setup_proposals import (
    EVENT_AUTO_APPLIED,
    EVENT_CREATED,
    EVENT_DECIDED,
    Decider,
    SetupProposalError,
    SetupProposalService,
    get_setup_service,
)
from agentos.health.evaluator import (
    SETUP_BUTTON_CHANNEL_TYPES,
    SETUP_CODE_CHANNEL_TYPES,
    valid_setup_approver_id,
)

log = structlog.get_logger(__name__)

CODE_TTL_MS = 10 * 60 * 1000
CODE_MAX_ATTEMPTS = 5
CODE_MAX_MINTS = 3
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 8
COMMAND = "/approve-setup"
_COMMAND_RE = re.compile(
    r"^/approve-setup(?:@\w+)?[ \t]+(sp_[0-9a-f]{16})"
    r"[ \t]+([A-Za-z0-9]{4}[- ]?[A-Za-z0-9]{4})[ \t]*$",
    re.IGNORECASE,
)

#: Longest message scanned for a leaked code (longer text is scanned up to here).
_LEAK_SCAN_CHARS = 4000


def mentions_command(text: str | None) -> bool:
    """Whether *text* mentions ``/approve-setup``, in any letter case."""
    return COMMAND in str(text or "").casefold()


#: What the sender is told. Fixed wording: no proposal text, no internal detail.
_REFUSALS: dict[str, str] = {
    "dm_only": "Setup proposals can only be decided in a direct message with this bot.",
    "not_approver": "You are not a setup approver for this bot.",
    "not_admitted": "You are not an admitted sender for this bot.",
    "unavailable": "Setup proposals are not available right now.",
    "not_found": "That setup proposal does not exist.",
    "not_pending": "That setup proposal is already decided or expired.",
    "hash_mismatch": "This card does not match the proposal any more. Open it in the console.",
    "expired": "That setup proposal expired. Nothing changed.",
    "already_decided": "That setup proposal was just decided by someone else.",
    "stale_revision": "The config changed after it was filed. Nothing was applied.",
    "doctor_error": "Applying it would leave the routing config with errors. Nothing was applied.",
    "apply_failed": "Applying it failed. Nothing was applied.",
    "invalid_card": "That button is not valid.",
    "bad_code": "That code is not valid. Get a new one in the console.",
    "code_locked": "That code is used up, expired or locked. Get a new one in the console.",
    "code_in_group": (
        "Setup approvals only work in a direct message. That code is void now: "
        "get a new one in the console."
    ),
    "code_usage": (
        "Send it as a single message, `/approve-setup <proposal id> <code>`, and nothing "
        "else. Any code in that message is void now: get a new one in the console."
    ),
    "console_required": (
        "This proposal can only be approved in the AgentOS console: it changes an agent's "
        "own access, routing or persona files, rewrites an existing agent's persona files, "
        "or widens session access."
    ),
    "no_codes": "This channel approves with the buttons on the card, not with a code.",
}


@dataclass(frozen=True)
class PressResult:
    ok: bool
    text: str
    reason: str = ""


def _refuse(reason: str, **fields: Any) -> PressResult:
    log.warning("setup.channel_refused", reason=reason, **fields)
    return PressResult(False, _REFUSALS.get(reason, "Refused."), reason)


# ── One-time codes ───────────────────────────────────────────────────────────


@dataclass
class _CodeEntry:
    salt: bytes
    digest: str
    channel: str
    approver: str | None
    content_hash: str
    expires_at: int
    attempts: int = 0
    consumed: bool = False


def _digest(salt: bytes, proposal_id: str, channel: str, code: str) -> str:
    material = salt + f"|{proposal_id}|{channel}|{code}".encode()
    return hashlib.sha256(material).hexdigest()


def normalize_code(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", raw).upper()


class SetupCodeStore:
    """One-time codes for approving a proposal on a channel without buttons.

    A code belongs to one proposal, one channel and, optionally, one approver. Only a
    salted hash of it is kept, in this process's memory (never written to disk, so a
    restart voids every code). It is single use, expires with the proposal or after
    :data:`CODE_TTL_MS`, whichever is first, and locks after :data:`CODE_MAX_ATTEMPTS`
    wrong tries. At most :data:`CODE_MAX_MINTS` codes are issued per proposal.
    """

    def __init__(self, *, clock_ms: Callable[[], int] | None = None) -> None:
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._entries: dict[str, _CodeEntry] = {}
        self._mints: dict[str, int] = {}

    def mint(
        self,
        proposal_id: str,
        *,
        channel: str,
        approver: str | None,
        content_hash: str,
        proposal_expires_at: int,
    ) -> tuple[str, int]:
        """A fresh code and its expiry (ms). Replaces any earlier code for the proposal."""
        if self._mints.get(proposal_id, 0) >= CODE_MAX_MINTS:
            raise SetupProposalError(
                "code_limit",
                f"{CODE_MAX_MINTS} codes were already issued for this proposal",
            )
        now = self._clock_ms()
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
        salt = secrets.token_bytes(16)
        expires_at = min(now + CODE_TTL_MS, int(proposal_expires_at))
        self._entries[proposal_id] = _CodeEntry(
            salt=salt,
            digest=_digest(salt, proposal_id, channel, code),
            channel=channel,
            approver=approver,
            content_hash=content_hash,
            expires_at=expires_at,
        )
        self._mints[proposal_id] = self._mints.get(proposal_id, 0) + 1
        return f"{code[:4]}-{code[4:]}", expires_at

    def revoke(self, proposal_id: str) -> None:
        self._entries.pop(proposal_id, None)

    def contains_code(self, channel: str, text: str) -> bool:
        """Whether *text* contains a live code for *channel*, however it is spaced or cased."""
        live = [
            (pid, e)
            for pid, e in self._entries.items()
            if e.channel == channel and not e.consumed and self._clock_ms() < e.expires_at
        ]
        if not live:
            return False
        flat = normalize_code(text[:_LEAK_SCAN_CHARS])
        found = False
        for start in range(max(len(flat) - _CODE_LENGTH + 1, 0)):
            window = flat[start : start + _CODE_LENGTH]
            for pid, entry in live:
                given = _digest(entry.salt, pid, channel, window)
                if hmac.compare_digest(given.encode(), entry.digest.encode()):
                    found = True
        return found

    def revoke_channel(self, channel: str) -> None:
        """Void every code minted for *channel* (one of them was typed where it can be read)."""
        for proposal_id in [pid for pid, e in self._entries.items() if e.channel == channel]:
            del self._entries[proposal_id]

    def verify(
        self, proposal_id: str, *, channel: str, sender: str, content_hash: str, code: str
    ) -> str:
        """``"ok"`` and consume the code, or the reason it was refused."""
        entry = self._entries.get(proposal_id)
        if entry is None or entry.consumed:
            return "no_code"
        if self._clock_ms() >= entry.expires_at:
            self._entries.pop(proposal_id, None)
            return "locked"
        if entry.attempts >= CODE_MAX_ATTEMPTS:
            return "locked"
        entry.attempts += 1
        given = _digest(entry.salt, proposal_id, channel, normalize_code(code))
        matches = hmac.compare_digest(given.encode(), entry.digest.encode())
        bound = (
            entry.channel == channel
            and (entry.approver is None or entry.approver == sender)
            and hmac.compare_digest(entry.content_hash.encode(), content_hash.encode())
        )
        if not (matches and bound):
            if entry.attempts >= CODE_MAX_ATTEMPTS:
                self._entries.pop(proposal_id, None)
            return "bad"
        entry.consumed = True
        self._entries.pop(proposal_id, None)
        return "ok"


# ── Cards and decisions ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class _CardRef:
    channel: str
    approver: str
    ref: str


@dataclass
class SetupChannelApprovals:
    """Sends proposal cards to approvers' DMs and takes their decisions."""

    config_getter: Callable[[], Any]
    channel_getter: Callable[[str], Any]
    service_getter: Callable[[], SetupProposalService | None] = get_setup_service
    clock_ms: Callable[[], int] | None = None
    codes: SetupCodeStore = field(default_factory=SetupCodeStore)
    _cards: dict[str, list[_CardRef]] = field(default_factory=dict, init=False, repr=False)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.clock_ms is not None:
            self.codes = SetupCodeStore(clock_ms=self.clock_ms)

    # ── Configuration ────────────────────────────────────────────────────────

    def _entries(self) -> list[Any]:
        config = self.config_getter()
        channels = getattr(getattr(config, "channels", None), "channels", None) or []
        return [
            entry
            for entry in channels
            if getattr(entry, "enabled", True) and list(getattr(entry, "setup_approvers", ()) or ())
        ]

    def _entry(self, name: str) -> Any | None:
        return next((entry for entry in self._entries() if entry.name == name), None)

    def approval_channels(self) -> dict[str, list[str]]:
        """The enabled channel entries that can take a decision, by how they take it.

        ``buttons``: Approve and Deny on a card in the approver's DM. ``codes``: a one-time
        code from the console, typed to the bot in a DM.
        """
        return {
            "buttons": [e.name for e in self._entries() if e.type in SETUP_BUTTON_CHANNEL_TYPES],
            "codes": self.code_channels(),
        }

    def code_approvers(self) -> list[dict[str, Any]]:
        """Per code channel, who may be given a code: what the console's code card offers."""
        return [
            {"channel": entry.name, "approvers": list(dict.fromkeys(entry.setup_approvers))}
            for entry in self._entries()
            if entry.type in SETUP_CODE_CHANNEL_TYPES and entry.setup_approvers
        ]

    def code_channels(self) -> list[str]:
        """Names of the enabled channel entries whose approvers decide with a code."""
        return [entry.name for entry in self._entries() if entry.type in SETUP_CODE_CHANNEL_TYPES]

    def _is_approver(self, entry: Any, sender_id: str) -> bool:
        sender = str(sender_id or "").strip()
        if entry.type == "email":
            sender = sender.lower()
        return bool(sender) and sender in set(entry.setup_approvers)

    def is_approver(self, channel: str, sender_id: str) -> bool:
        """Whether *sender_id* is listed as a setup approver of the channel entry *channel*."""
        entry = self._entry(channel)
        return entry is not None and self._is_approver(entry, sender_id)

    def verifies_sender(self, channel: str) -> bool:
        """Whether the channel entry *channel*'s platform authenticates the sender id.

        Telegram, Slack and Discord name the sender themselves; an email ``From`` is
        whatever the message says. Only the first can make a direct message your own.
        """
        entry = self._entry(channel)
        return entry is not None and entry.type in SETUP_BUTTON_CHANNEL_TYPES

    def has_approvers(self, channel: str) -> bool:
        """Whether the channel entry *channel* lists any ``setup_approvers``."""
        return self._entry(channel) is not None

    def _service(self) -> SetupProposalService | None:
        return self.service_getter()

    # ── Events: deliver and close cards ──────────────────────────────────────

    async def on_event(self, event: str, payload: dict[str, Any]) -> None:
        """The service's listener. Cards go out in the background, so a slow DM delays nothing."""
        if event == EVENT_AUTO_APPLIED:
            self._spawn(self.announce_auto(payload))
            return
        view = payload.get("proposal")
        if not isinstance(view, dict):
            return
        if event == EVENT_CREATED:
            self._spawn(self.deliver(view))
        elif event == EVENT_DECIDED:
            self._spawn(self.close(view))

    async def announce_auto(self, payload: dict[str, Any]) -> bool:
        """Tell the chat a proposal was applied at once: sent by the gateway, not the agent.

        Only for a direct message from an approver; the console shows its own card.
        """
        from agentos.channels.types import OutgoingMessage

        origin = payload.get("origin") or {}
        if origin.get("surface") != "channel_dm":
            return False
        adapter = self.channel_getter(str(origin.get("channel") or ""))
        text = str(payload.get("text") or "")
        if adapter is None or not text or not origin.get("replyTo"):
            log.warning("setup.auto_notice_not_sent", reason="no_target")
            return False
        try:
            await adapter.send(OutgoingMessage(content=text, reply_to=str(origin["replyTo"])))
        except Exception as exc:  # noqa: BLE001 - the change stands; the transcript has the notice
            log.warning(
                "setup.auto_notice_not_sent",
                channel=origin.get("channel"),
                error_type=type(exc).__name__,
                error=str(exc)[:200],
            )
            return False
        return True

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Wait for the card deliveries and updates in flight (tests, shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def deliver(self, view: dict[str, Any]) -> list[_CardRef]:
        """Send the card to every approver's DM; skip, and log, any that cannot be reached."""
        if view.get("status") != "pending":
            return []
        sent: list[_CardRef] = []
        for entry in self._entries():
            if entry.type not in SETUP_BUTTON_CHANNEL_TYPES:
                continue  # no buttons: the operator mints a code in the console instead
            adapter = self.channel_getter(entry.name)
            send = getattr(adapter, "send_setup_card", None)
            if not callable(send):
                log.info("setup.channel_card_skipped", channel=entry.name, reason="no_adapter")
                continue
            for approver in dict.fromkeys(entry.setup_approvers):
                if not valid_setup_approver_id(entry.type, approver):
                    log.warning(
                        "setup.channel_card_skipped",
                        channel=entry.name,
                        approver=approver,
                        reason="not_a_user_id",
                    )
                    continue
                if not _admits_dm(adapter, approver):
                    log.info(
                        "setup.channel_card_skipped",
                        channel=entry.name,
                        approver=approver,
                        reason="not_admitted",
                    )
                    continue
                try:
                    ref = await send(approver, view)
                except Exception as exc:  # noqa: BLE001 - one unreachable approver must not stop the rest
                    log.warning(
                        "setup.channel_card_skipped",
                        channel=entry.name,
                        approver=approver,
                        reason="send_failed",
                        error_type=type(exc).__name__,
                        error=str(exc)[:200],
                    )
                    continue
                if ref:
                    card = _CardRef(entry.name, approver, str(ref))
                    self._cards.setdefault(str(view["id"]), []).append(card)
                    sent.append(card)
        await self._close_if_decided_meanwhile(view)
        return sent

    async def _close_if_decided_meanwhile(self, view: dict[str, Any]) -> None:
        """A decision that landed while the cards were going out closed nothing; close them now."""
        service = self._service()
        if service is None or str(view["id"]) not in self._cards:
            return
        try:
            current = await service.get(str(view["id"]))
        except SetupProposalError:
            return
        if current["status"] != "pending":
            await self.close(current)

    async def close(self, view: dict[str, Any]) -> None:
        """Rewrite every card of a proposal that is no longer pending (decided, failed, expired)."""
        if view.get("status") == "pending":
            return
        self.codes.revoke(str(view.get("id")))
        for card in self._cards.pop(str(view.get("id")), []):
            adapter = self.channel_getter(card.channel)
            update = getattr(adapter, "update_setup_card", None)
            if not callable(update):
                continue
            try:
                await update(card.ref, view)
            except Exception as exc:  # noqa: BLE001 - a stale card is cosmetic; the decision stands
                log.warning(
                    "setup.channel_card_update_failed",
                    channel=card.channel,
                    error_type=type(exc).__name__,
                    error=str(exc)[:200],
                )

    # ── Decisions ────────────────────────────────────────────────────────────

    def _gate(
        self, channel: str, sender_id: str, *, is_dm: bool, admitted: bool
    ) -> tuple[Any | None, PressResult | None]:
        """The checks every channel decision passes: DM, approver, admitted sender."""
        if not is_dm:
            return None, _refuse("dm_only", channel=channel, sender=sender_id)
        entry = self._entry(channel)
        if entry is None or not self._is_approver(entry, sender_id):
            return None, _refuse("not_approver", channel=channel, sender=sender_id)
        if not admitted:
            return None, _refuse("not_admitted", channel=channel, sender=sender_id)
        return entry, None

    async def handle_press(
        self, channel: str, *, sender_id: str, is_dm: bool, admitted: bool, token: str
    ) -> PressResult:
        """A button press; the adapter vouches for *sender_id* and *is_dm*."""
        press = parse_button_token(token)
        if press is None:
            return _refuse("invalid_card", channel=channel, sender=sender_id)
        _entry, refusal = self._gate(channel, sender_id, is_dm=is_dm, admitted=admitted)
        if refusal is not None:
            return refusal
        service = self._service()
        if service is None:
            return _refuse("unavailable", channel=channel)
        try:
            view = await service.get(press.proposal_id)
        except SetupProposalError:
            return _refuse("not_found", channel=channel, sender=sender_id)
        if view["status"] != "pending":
            return _refuse(
                "not_pending", channel=channel, sender=sender_id, proposal=press.proposal_id
            )
        if view.get("requiresConsole"):
            return _refuse(
                "console_required", channel=channel, sender=sender_id, proposal=press.proposal_id
            )
        if not hmac.compare_digest(
            press.hash_prefix.encode(), str(view["contentHash"])[: len(press.hash_prefix)].encode()
        ):
            return _refuse(
                "hash_mismatch", channel=channel, sender=sender_id, proposal=press.proposal_id
            )
        decider = Decider(
            conn_id=f"channel:{channel}:{sender_id}",
            surface="channel",
            channel=channel,
            sender_id=str(sender_id),
        )
        return await self._decide(
            service, view, press.decision == APPROVE, decider, channel=channel, sender=sender_id
        )

    async def _decide(
        self,
        service: SetupProposalService,
        view: dict[str, Any],
        approve: bool,
        decider: Decider,
        *,
        channel: str,
        sender: str,
    ) -> PressResult:
        try:
            if approve:
                await service.approve(view["id"], content_hash=view["contentHash"], decider=decider)
            else:
                await service.deny(view["id"], reason=None, decider=decider)
        except SetupProposalError as exc:
            reason = exc.code if exc.code in _REFUSALS else "apply_failed"
            return _refuse(reason, channel=channel, sender=sender, proposal=view["id"])
        log.info(
            "setup.channel_decided",
            proposal=view["id"],
            channel=channel,
            sender=sender,
            decision="approved" if approve else "denied",
            surface=decider.surface,
        )
        return PressResult(
            True, "Approved. The changes were applied." if approve else "Denied. Nothing changed."
        )

    async def handle_command(
        self, channel: str, *, sender_id: str, is_dm: bool, admitted: bool, text: str
    ) -> str | None:
        """Any message that mentions ``/approve-setup``; ``None`` when *text* does not.

        The reply is what the sender is told; ``""`` means swallow it without a reply (the
        sender is not an approver, who learn nothing from the bot). The caller must keep
        the message away from agent turns and transcripts whenever this is not ``None``.
        Only an approver can void codes by typing the command: anyone else's message is
        dropped. *is_dm* must be a positive direct-message signal from the caller.
        """
        if not mentions_command(text):
            return None
        entry = self._entry(channel)
        if entry is None or not self._is_approver(entry, sender_id):
            log.warning("setup.channel_command_ignored", channel=channel, sender=sender_id)
            return ""
        if not is_dm:
            # An approver typed the command where others can read it: void the codes.
            self.codes.revoke_channel(channel)
            log.warning("setup.channel_code_in_group", channel=channel)
            return _REFUSALS["code_in_group"]
        if entry.type not in SETUP_CODE_CHANNEL_TYPES:
            return _refuse("no_codes", channel=channel, sender=sender_id).text
        first_line = next(
            (line.strip() for line in str(text or "").splitlines() if line.strip()), ""
        )
        match = _COMMAND_RE.match(first_line)
        if match is None or len([ln for ln in str(text).splitlines() if ln.strip()]) != 1:
            # Not exactly the command (second line, trailing text, a mistyped id): the code in
            # it, if any, is spent.
            self.codes.revoke_channel(channel)
            return _refuse("code_usage", channel=channel, sender=sender_id).text
        proposal_id, code = match.group(1).lower(), match.group(2)
        _entry, refusal = self._gate(channel, sender_id, is_dm=is_dm, admitted=admitted)
        if refusal is not None:
            return refusal.text
        service = self._service()
        if service is None:
            return _REFUSALS["unavailable"]
        try:
            view = await service.get(proposal_id)
        except SetupProposalError:
            # Most likely a mistyped id next to a live code: spend it.
            self.codes.revoke_channel(channel)
            return _refuse("not_found", channel=channel, sender=sender_id).text
        if view["status"] != "pending":
            return _refuse("not_pending", channel=channel, sender=sender_id).text
        if view.get("requiresConsole"):
            return _refuse("console_required", channel=channel, sender=sender_id).text
        outcome = self.codes.verify(
            proposal_id,
            channel=channel,
            sender=str(sender_id),
            content_hash=str(view["contentHash"]),
            code=code,
        )
        if outcome != "ok":
            return _refuse(
                "code_locked" if outcome == "locked" else "bad_code",
                channel=channel,
                sender=sender_id,
                proposal=proposal_id,
                detail=outcome,
            ).text
        decider = Decider(
            conn_id=f"channel:{channel}:{sender_id}",
            surface="channel_code",
            channel=channel,
            sender_id=str(sender_id),
        )
        result = await self._decide(service, view, True, decider, channel=channel, sender=sender_id)
        return result.text

    def void_leaked_codes(self, channel: str, text: str | None) -> bool:
        """Void the channel's codes when *text*, from anyone, contains one of them.

        A code typed anywhere but the approver's own command (a group, a quote, a paste in
        another message) is readable by others, so it is spent. ``True`` when one was.
        """
        if not text or not self.codes.contains_code(channel, str(text)):
            return False
        self.codes.revoke_channel(channel)
        log.warning("setup.channel_code_leaked", channel=channel)
        return True

    # ── Codes (the operator RPC) ─────────────────────────────────────────────

    async def mint_code(
        self, proposal_id: str, *, channel: str, approver: str | None = None
    ) -> dict[str, Any]:
        """Issue a one-time code for *channel*. Called from the operator-only RPC."""
        service = self._service()
        if service is None:
            raise SetupProposalError("unavailable", _REFUSALS["unavailable"])
        entry = self._entry(channel)
        if entry is None or entry.type not in SETUP_CODE_CHANNEL_TYPES:
            raise SetupProposalError(
                "no_approvers",
                f"channel {channel!r} has no setup approvers that take a code",
                details={"channels": self.code_channels()},
            )
        if approver is None:
            # A code belongs to one person unless the operator chooses otherwise: with one
            # approver it is theirs; with several the operator says which.
            approvers = list(dict.fromkeys(entry.setup_approvers))
            if len(approvers) != 1:
                raise SetupProposalError(
                    "approver_required",
                    f"channel {channel!r} has {len(approvers)} setup approvers; "
                    "say which one the code is for",
                    details={"approvers": approvers},
                )
            approver = approvers[0]
        if not self._is_approver(entry, approver):
            raise SetupProposalError(
                "no_approvers", f"{approver!r} is not a setup approver of channel {channel!r}"
            )
        view = await service.get(proposal_id)
        if view["status"] != "pending":
            raise SetupProposalError(
                "already_decided",
                f"proposal {proposal_id} is already {view['status']}",
                details={"status": view["status"]},
            )
        if view.get("requiresConsole"):
            raise SetupProposalError("console_required", _REFUSALS["console_required"])
        code, expires_at = self.codes.mint(
            proposal_id,
            channel=channel,
            approver=approver.lower() if approver and entry.type == "email" else approver,
            content_hash=str(view["contentHash"]),
            proposal_expires_at=int(view["expiresAt"]),
        )
        log.info("setup.channel_code_minted", proposal=proposal_id, channel=channel)
        return {
            "proposalId": proposal_id,
            "channel": channel,
            "approver": approver,
            "code": code,
            "expiresAt": expires_at,
            "attempts": CODE_MAX_ATTEMPTS,
            "command": f"{COMMAND} {proposal_id} {code}",
        }


def _admits_dm(adapter: Any, sender_id: str) -> bool:
    """Whether the adapter's own sender admission lets *sender_id* in, in a DM."""
    from agentos.channels.types import IncomingMessage

    evaluate = getattr(adapter, "evaluate_access", None)
    if not callable(evaluate):
        return False
    try:
        decision = evaluate(
            IncomingMessage(sender_id=sender_id, channel_id=sender_id, content=""),
            is_group=False,
            mentioned=True,
        )
    except Exception:  # noqa: BLE001 - an adapter that cannot say is not an admission
        return False
    return bool(getattr(decision, "admit", False))


_approvals: SetupChannelApprovals | None = None


def set_setup_channel_approvals(value: SetupChannelApprovals | None) -> None:
    """Install the process's channel approvals (gateway boot); ``None`` turns them off."""
    global _approvals
    _approvals = value


def get_setup_channel_approvals() -> SetupChannelApprovals | None:
    return _approvals


__all__ = [
    "CODE_MAX_ATTEMPTS",
    "CODE_MAX_MINTS",
    "CODE_TTL_MS",
    "COMMAND",
    "mentions_command",
    "DENY",
    "PressResult",
    "SetupChannelApprovals",
    "SetupCodeStore",
    "get_setup_channel_approvals",
    "normalize_code",
    "set_setup_channel_approvals",
]
