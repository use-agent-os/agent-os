"""Shared sandbox posture status payloads."""

from __future__ import annotations

from typing import Any


def posture(config: Any) -> str:
    sandbox_enabled = bool(config.sandbox.sandbox)
    grading_enabled = bool(config.sandbox.security_grading)
    from agentos.permissions import configured_default_elevated

    # The elevation token the configured mode stands for ("off" when the config
    # keeps the sandboxed posture), so ``permissions.mode`` and the older
    # ``permissions.default_mode`` report the same posture.
    default_mode = configured_default_elevated(config) or "off"
    if sandbox_enabled and grading_enabled and default_mode == "off":
        return "on"
    if not sandbox_enabled and not grading_enabled and default_mode in {"bypass", "full"}:
        return default_mode
    return "custom"


def status_payload(config: Any, *, restart_required: bool = False) -> dict[str, Any]:
    from agentos.permission_modes import public_mode_name
    from agentos.permissions import configured_default_elevated

    return {
        "posture": posture(config),
        "sandbox": {
            "sandbox": bool(config.sandbox.sandbox),
            "security_grading": bool(config.sandbox.security_grading),
        },
        "permissions": {
            "default_mode": str(config.permissions.default_mode),
            "mode": public_mode_name(configured_default_elevated(config)) or "sandboxed",
        },
        "restart_required": restart_required,
    }
