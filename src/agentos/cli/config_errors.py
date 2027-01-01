"""What to tell the operator about a gateway config that does not load."""

from __future__ import annotations

import os


def config_error_lines(exc: Exception) -> list[str] | None:
    """The reason, then a line per bad setting; ``None`` when *exc* is another error.

    Each setting is ``key: reason``, with the environment variable named when one is
    set for that key, since that is what the operator has to fix or unset. Never the
    value itself, which can be a secret.
    """
    import tomllib

    from pydantic import ValidationError

    if isinstance(exc, tomllib.TOMLDecodeError):
        return [f"the config file is not valid TOML: {exc}"]
    if not isinstance(exc, ValidationError) or exc.title != "GatewayConfig":
        return None
    lines = ["the gateway configuration is invalid"]
    for error in exc.errors():
        loc = ".".join(str(part) for part in error.get("loc", ()))
        reason = str(error.get("msg") or "invalid value")
        env_key = "AGENTOS_GATEWAY_" + loc.upper().replace(".", "__")
        source = f" (set by {env_key})" if env_key in os.environ else ""
        lines.append(f"  {loc}: {reason}{source}")
    return lines
