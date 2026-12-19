"""Contract of the methods ``agentos.gateway.rpc_learning`` registers."""

from __future__ import annotations

from typing import Literal

from agentos.gateway.contract.spec import MethodSpec, NoParams, WireModel


class PreferenceItem(WireModel):
    id: str
    agentId: str  # noqa: N815 - wire name
    #: A catalog id (``reporting.style``) or a learned ``behavior:<verb:object>``
    #: / ``workflow:<verb:object>>…`` key.
    preference: str
    variant: str
    status: Literal["pending", "accepted"]
    reason: str
    #: The fixed sentence an accepted item adds to the owner's system context.
    instruction: str
    createdAt: str  # noqa: N815 - wire name
    decidedAt: str  # noqa: N815 - wire name
    #: The fixed variants ``edit`` may pick; never free text.
    variants: list[str]
    #: Distinct conversations it was seen in (at most 8 are kept).
    count: int
    kind: Literal["preference", "behavior", "workflow", "correction"]
    #: The accepted item's id a correction replaces once accepted.
    supersedes: str | None = None
    #: An inert SKILL.md draft (workflows only): for download, never installed.
    draft: str | None = None
    #: ``verb:object`` tokens of a behavior or workflow, in order.
    steps: list[str] | None = None


class PreferencesView(WireModel):
    enabled: bool
    activatedAt: str  # noqa: N815 - wire name
    #: Pass back to ``learning.preferences.update``; a stale one is refused.
    revision: str
    items: list[PreferenceItem]
    #: Agent id → preferences (or ``correction:<preference>``) not suggested again.
    suppressed: dict[str, list[str]]


class PreferencesUpdateParams(WireModel):
    action: Literal["enable", "disable", "clear", "accept", "dismiss", "revoke", "edit"]
    #: The item, for ``accept``, ``dismiss``, ``revoke`` and ``edit``.
    id: str | None = None
    #: One of the item's ``variants``, for ``edit``.
    variant: str | None = None
    #: Must be ``true``: the owner confirmed this change.
    confirmed: Literal[True]
    #: The ``revision`` of the view the decision was made on.
    revision: str


SPECS: dict[str, MethodSpec] = {
    "learning.preferences.list": MethodSpec(params=NoParams, result=PreferencesView),
    "learning.preferences.update": MethodSpec(
        params=PreferencesUpdateParams, result=PreferencesView
    ),
}

PENDING: frozenset[str] = frozenset()
