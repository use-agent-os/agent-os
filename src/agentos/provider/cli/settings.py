"""Operator settings for the subscription CLI providers.

The gateway pushes its ``[cli_providers]`` config section here at boot and on
every config commit (the same pattern as the auxiliary client); a provider
built before that, or outside a gateway, runs on the defaults.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

DEFAULT_FRESH_TIMEOUT_S = 600.0
DEFAULT_RESUME_TIMEOUT_S = 600.0
DEFAULT_TOOL_WAIT_TIMEOUT_S = 1800.0
DEFAULT_RESEED_MAX_CHARS = 12_000


@dataclass(frozen=True)
class CliProviderSettings:
    """Settings of one CLI provider (``claude_cli`` or ``codex_cli``)."""

    # Binary to run; empty means the backend's default name, found on PATH.
    command: str = ""
    # Appended to the generated argv, for flags this provider does not model.
    extra_args: tuple[str, ...] = ()
    # Seconds without any CLI output, while no tool call is waiting, before a
    # run is abandoned: for a new native session and for a resumed one.
    fresh_timeout_s: float = DEFAULT_FRESH_TIMEOUT_S
    resume_timeout_s: float = DEFAULT_RESUME_TIMEOUT_S
    # Seconds a run may stay parked on a tool call the engine never answers.
    tool_wait_timeout_s: float = DEFAULT_TOOL_WAIT_TIMEOUT_S
    # Pass the vendor API-key variables through to the CLI. Off by default so
    # the CLI uses the subscription it is logged in with.
    allow_api_key_env: bool = False
    # Size of the transcript rendered into a new native session's first message.
    reseed_max_chars: int = DEFAULT_RESEED_MAX_CHARS


_settings: dict[str, CliProviderSettings] = {}


def _coerce(raw: Any) -> CliProviderSettings:
    defaults = CliProviderSettings()

    def number(name: str, minimum: float) -> float:
        try:
            value = float(getattr(raw, name, getattr(defaults, name)))
        except (TypeError, ValueError):
            return float(getattr(defaults, name))
        return value if value >= minimum else float(getattr(defaults, name))

    extra = getattr(raw, "extra_args", ()) or ()
    return CliProviderSettings(
        command=str(getattr(raw, "command", "") or "").strip(),
        extra_args=tuple(str(arg) for arg in extra),
        fresh_timeout_s=number("fresh_timeout_s", 1.0),
        resume_timeout_s=number("resume_timeout_s", 1.0),
        tool_wait_timeout_s=number("tool_wait_timeout_s", 1.0),
        allow_api_key_env=bool(getattr(raw, "allow_api_key_env", False)),
        reseed_max_chars=int(number("reseed_max_chars", 0.0)),
    )


def configure_cli_providers(config: Any) -> None:
    """Install the ``[cli_providers]`` section (``None`` restores defaults)."""
    _settings.clear()
    if config is None:
        return
    for provider_id in ("claude_cli", "codex_cli"):
        raw = getattr(config, provider_id, None)
        if raw is not None:
            _settings[provider_id] = _coerce(raw)


def settings_for(provider_id: str) -> CliProviderSettings:
    return _settings.get(provider_id, CliProviderSettings())
