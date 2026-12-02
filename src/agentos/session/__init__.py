"""agentos.session — Session management: lifecycle, storage, key construction, compaction."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agentos.session.compaction import (
        CompactionConfig,
        CompactionRequest,
        CompactionResult,
        build_compaction_config_from_provider,
        call_compact_with_optional_config,
        compact_accepts_config,
        compact_context,
    )
    from agentos.session.keys import (
        DmScope,
        PeerKind,
        build_channel_key,
        build_cron_key,
        build_direct_key,
        build_group_key,
        build_main_key,
        build_subagent_key,
        build_thread_key,
        build_webchat_key,
        canonicalize_session_key,
        derive_chat_type,
        normalize_account_id,
        normalize_agent_id,
        parse_thread_suffix,
    )
    from agentos.session.manager import SessionManager
    from agentos.session.models import (
        AgentTaskRecord,
        AgentTaskStatus,
        ChatType,
        InputProvenanceKind,
        QueueMode,
        SendPolicy,
        SessionIntent,
        SessionNode,
        SessionStatus,
        SessionSummary,
        TranscriptEntry,
    )
    from agentos.session.naming import MAX_SESSION_NAME_LENGTH, normalize_session_name
    from agentos.session.storage import SessionStorage

# Public name -> defining submodule, resolved on first access (PEP 562).
# `manager` and `models` pull in sqlmodel/sqlalchemy, which callers that only
# need `session.keys` (gateway config, usage accounting, the CLI) should not pay.
_LAZY_EXPORTS: dict[str, str] = {
    "CompactionConfig": "agentos.session.compaction",
    "CompactionRequest": "agentos.session.compaction",
    "CompactionResult": "agentos.session.compaction",
    "build_compaction_config_from_provider": "agentos.session.compaction",
    "call_compact_with_optional_config": "agentos.session.compaction",
    "compact_accepts_config": "agentos.session.compaction",
    "compact_context": "agentos.session.compaction",
    "DmScope": "agentos.session.keys",
    "PeerKind": "agentos.session.keys",
    "build_channel_key": "agentos.session.keys",
    "build_cron_key": "agentos.session.keys",
    "build_direct_key": "agentos.session.keys",
    "build_group_key": "agentos.session.keys",
    "build_main_key": "agentos.session.keys",
    "build_subagent_key": "agentos.session.keys",
    "build_thread_key": "agentos.session.keys",
    "build_webchat_key": "agentos.session.keys",
    "canonicalize_session_key": "agentos.session.keys",
    "derive_chat_type": "agentos.session.keys",
    "normalize_account_id": "agentos.session.keys",
    "normalize_agent_id": "agentos.session.keys",
    "parse_thread_suffix": "agentos.session.keys",
    "SessionManager": "agentos.session.manager",
    "AgentTaskRecord": "agentos.session.models",
    "AgentTaskStatus": "agentos.session.models",
    "ChatType": "agentos.session.models",
    "InputProvenanceKind": "agentos.session.models",
    "QueueMode": "agentos.session.models",
    "SendPolicy": "agentos.session.models",
    "SessionIntent": "agentos.session.models",
    "SessionNode": "agentos.session.models",
    "SessionStatus": "agentos.session.models",
    "SessionSummary": "agentos.session.models",
    "TranscriptEntry": "agentos.session.models",
    "MAX_SESSION_NAME_LENGTH": "agentos.session.naming",
    "normalize_session_name": "agentos.session.naming",
    "SessionStorage": "agentos.session.storage",
}


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module_path), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    # Models
    "SessionNode",
    "SessionSummary",
    "TranscriptEntry",
    "AgentTaskRecord",
    "SessionStatus",
    "AgentTaskStatus",
    "ChatType",
    "QueueMode",
    "SendPolicy",
    "SessionIntent",
    "InputProvenanceKind",
    # Storage
    "SessionStorage",
    # Manager
    "SessionManager",
    # Keys
    "DmScope",
    "PeerKind",
    "build_main_key",
    "build_webchat_key",
    "build_direct_key",
    "build_group_key",
    "build_channel_key",
    "build_thread_key",
    "build_subagent_key",
    "build_cron_key",
    "canonicalize_session_key",
    "parse_thread_suffix",
    "derive_chat_type",
    "normalize_agent_id",
    "normalize_account_id",
    # Naming
    "MAX_SESSION_NAME_LENGTH",
    "normalize_session_name",
    # Compaction
    "CompactionConfig",
    "CompactionRequest",
    "CompactionResult",
    "build_compaction_config_from_provider",
    "call_compact_with_optional_config",
    "compact_accepts_config",
    "compact_context",
]
