"""Names and records shared by the ticket policy, engine and store."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Final

SOURCE: Final = "github"

#: Every tool a ticket turn may use. Both only read. The route carries this set
#: as the turn's authority ceiling (``gateway.routing``), so an agent's own tool
#: policy can take tools away from a ticket turn and never add one.
TICKET_TOOLS: Final[frozenset[str]] = frozenset({"read_file", "list_dir"})
#: The same for a turn that writes a change: files, and nothing that starts a
#: program. They reach the one folder the run made for it (``gateway.work_change``).
CHANGE_TOOLS: Final[frozenset[str]] = TICKET_TOOLS | {"write_file", "edit_file", "apply_patch"}

ACCEPT_OFF: Final = "off"
ACCEPT_OBSERVE: Final = "observe"

# Decisions on an event.
ACCEPTED: Final = "accepted"
JOINED: Final = "joined"
WOULD_ACCEPT: Final = "would_accept"
REFUSED: Final = "refused"
#: Nothing to do and nothing to record.
IGNORED: Final = "ignored"

# Stages of a ticket. Only ``stopped`` ends one: an answered ticket stays open
# for follow-ups until the owner stops it.
QUEUED: Final = "queued"
RUNNING: Final = "running"
REPLYING: Final = "replying"
ANSWERED: Final = "answered"
NEEDS_YOU: Final = "needs_you"
STOPPED: Final = "stopped"
STAGES: Final[tuple[str, ...]] = (QUEUED, RUNNING, REPLYING, ANSWERED, NEEDS_YOU, STOPPED)

#: How often one batch of comments is run before the ticket waits for the owner:
#: the first run and two more after the gateway went away in the middle of one.
#: Counted when a run is claimed, so a run that took the process with it counts.
MAX_TRIES: Final = 3

#: Characters of a comment kept with its event, and of one that was refused.
MAX_EVENT_TEXT: Final = 8_000
MAX_REFUSED_TEXT: Final = 500


@dataclass(frozen=True, slots=True)
class Comment:
    """One issue or pull request comment, as GitHub reported it when it was verified."""

    event_id: str
    thread_key: str
    number: int
    title: str
    thread_url: str
    text: str
    url: str
    created_at_ms: int
    #: Numeric account id; ``None`` when GitHub names no author.
    actor_id: int | None
    actor_login: str
    #: The author is a user account, not a bot, an app or a deleted account.
    person: bool = True
    via_app: bool = False
    #: The comment was edited, and by whom (``None``: GitHub names no editor).
    edited: bool = False
    editor_id: int | None = None
    is_pull: bool = False
    #: It was deleted between the list and the second read; there is no text.
    gone: bool = False


@dataclass(frozen=True, slots=True)
class ChangePolicy:
    """Who may ask for a change of the code, and how often in any 24 hours."""

    allowed_ids: frozenset[int] = field(default_factory=frozenset)
    max_per_day: int = 5


@dataclass(frozen=True, slots=True)
class Policy:
    """Who may ask, as the owner configured it when the comment was decided."""

    account_id: int
    account_login: str
    accept_mode: str = ACCEPT_OBSERVE
    allowed_ids: frozenset[int] = field(default_factory=frozenset)
    max_per_day: int = 20
    #: ``None`` while nobody can ask for a change: whoever tries asks a question then.
    change: ChangePolicy | None = None

    @property
    def version(self) -> str:
        """A short name for exactly this policy, kept with every decision."""
        parts: dict[str, Any] = {
            "account": self.account_id,
            "accept_mode": self.accept_mode,
            "allowed": sorted(self.allowed_ids),
            "max_per_day": self.max_per_day,
        }
        if self.change is not None:
            parts["change"] = [sorted(self.change.allowed_ids), self.change.max_per_day]
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:12]


@dataclass(frozen=True, slots=True)
class Decision:
    """What happens with one comment, and why."""

    outcome: str
    reason: str
    mentioned: bool = False

    @property
    def stored(self) -> bool:
        return self.outcome != IGNORED

    @property
    def starts_run(self) -> bool:
        return self.mentioned and self.outcome in (ACCEPTED, JOINED)


def delivery_id(ticket_id: str, attempt: int) -> str:
    """The fixed id of the one reply a run owes. Also its hidden marker on GitHub."""
    return f"work:{ticket_id}:{attempt}"


def cut(text: str, limit: int) -> str:
    """*text*, at most *limit* characters, saying so when something was left out."""
    if len(text) <= limit:
        return text
    note = "\n[cut]"
    return text[: max(0, limit - len(note))].rstrip() + note


Row = dict[str, Any]
