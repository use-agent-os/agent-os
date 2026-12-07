"""Compatibility exports for the application approval queue service."""

from agentos.application.approval_denial import (
    OWNER_TURN_PARAMS_KEY,
    clean_deny_reason,
    denial_message,
    denial_record,
)
from agentos.application.approval_events import (
    NO_ALWAYS_ALLOW_KEY,
    NO_MODE_SWITCH_KEY,
    REPOSITORY_COMMAND_SOURCE,
    approval_display_title,
    approval_gate_refusal,
)
from agentos.application.approval_queue import (
    VALID_APPROVAL_MODES,
    VALID_ELEVATED_MODES,
    ApprovalAnswerConflictError,
    ApprovalQueue,
    ApprovalQueueOwnedByGatewayError,
    ApprovalSettings,
    PendingApproval,
    claim_local_approval_surface,
    get_approval_queue,
    reset_approval_queue,
)

__all__ = [
    "NO_ALWAYS_ALLOW_KEY",
    "NO_MODE_SWITCH_KEY",
    "OWNER_TURN_PARAMS_KEY",
    "REPOSITORY_COMMAND_SOURCE",
    "VALID_APPROVAL_MODES",
    "VALID_ELEVATED_MODES",
    "ApprovalAnswerConflictError",
    "ApprovalQueue",
    "ApprovalQueueOwnedByGatewayError",
    "ApprovalSettings",
    "PendingApproval",
    "approval_display_title",
    "approval_gate_refusal",
    "claim_local_approval_surface",
    "clean_deny_reason",
    "denial_message",
    "denial_record",
    "get_approval_queue",
    "reset_approval_queue",
]
