from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from agentos.cli_quoting import quote_cli_arg
from agentos.health.control_ui import BUILD_CMD
from agentos.health.model import FixStep, HealthFinding

_LEGACY_PROVIDER_REPLACEMENTS = {
    "zai": "zhipu",
}
_API_KEY_PLACEHOLDER = "YOUR_API_KEY"
_ONNX_DIR_PLACEHOLDER = "PATH_TO_ONNX_MODELS"


def _known_provider_ids(rows: list[dict[str, Any]]) -> list[str]:
    return [provider_id for row in rows if (provider_id := str(row.get("providerId") or ""))]


def _replacement_provider(active: str, known_provider_ids: list[str]) -> str:
    replacement = _LEGACY_PROVIDER_REPLACEMENTS.get(active)
    if replacement in known_provider_ids:
        return replacement
    if "openrouter" in known_provider_ids:
        return "openrouter"
    return known_provider_ids[0] if known_provider_ids else "openrouter"


def _int_from_payload(payload: dict[str, Any], *keys: str) -> int:
    for key in keys:
        value = payload.get(key)
        if value in (None, ""):
            continue
        try:
            return int(str(value))
        except (TypeError, ValueError):
            continue
    return 0


def _command_arg(value: str) -> str:
    return quote_cli_arg(value)


def _diagnostic_incomplete(
    surface: str,
    *,
    expected_key: str,
    inspect_command: str,
) -> list[HealthFinding]:
    return [
        HealthFinding(
            id=f"{surface}.diagnostic.incomplete",
            severity="warn",
            readiness_impact="degrades",
            surface=surface,
            title=f"{surface.replace('_', ' ').title()} diagnostics are incomplete",
            detail=(
                f"{surface.replace('_', ' ').title()} diagnostics did not include "
                f"{expected_key}, so the state could not be interpreted."
            ),
            evidence={"expectedKey": expected_key},
            fix_steps=[
                FixStep(label="Inspect diagnostics", command=inspect_command),
                FixStep(label="Restart gateway", command="agentos gateway restart"),
            ],
            restart_required=True,
        )
    ]


def evaluate_provider(payload: dict[str, Any]) -> list[HealthFinding]:
    raw_rows = payload.get("providers")
    if not isinstance(raw_rows, list):
        return [
            HealthFinding(
                id="provider.diagnostic.incomplete",
                severity="error",
                readiness_impact="blocks_ready",
                surface="provider",
                title="Provider diagnostics are incomplete",
                detail=(
                    "Provider diagnostics did not include providers, "
                    "so active provider readiness could not be interpreted."
                ),
                evidence={"expectedKey": "providers"},
                fix_steps=[
                    FixStep(
                        label="Inspect providers",
                        command="agentos providers status --json",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]

    findings: list[HealthFinding] = []
    active = str(payload.get("activeProvider") or "")
    rows = raw_rows
    active_row = next((row for row in rows if row.get("active")), None)
    known_provider_ids = _known_provider_ids(rows)
    if not active_row:
        if active and active not in known_provider_ids:
            provider_id = _replacement_provider(active, known_provider_ids)
            return [
                HealthFinding(
                    id="provider.active.unknown",
                    severity="error",
                    surface="provider",
                    title="Active provider is unknown",
                    detail=(
                        f"{active} is configured as the active provider, but this "
                        "AgentOS build does not recognize it."
                    ),
                    evidence={
                        "activeProvider": active,
                        "knownProviders": known_provider_ids,
                    },
                    fix_steps=[
                        FixStep(
                            label="List supported providers",
                            command="agentos providers list --json",
                        ),
                        FixStep(
                            label="Configure a supported provider",
                            command=(
                                "agentos providers configure "
                                f"{provider_id} --api-key {_API_KEY_PLACEHOLDER}"
                            ),
                        ),
                        FixStep(label="Restart gateway", command="agentos gateway restart"),
                    ],
                    restart_required=True,
                )
            ]

        provider_id = active or _replacement_provider(active, known_provider_ids)
        return [
            HealthFinding(
                id="provider.active.missing",
                severity="error",
                surface="provider",
                title="No active provider is available",
                detail="The gateway did not report a buildable active LLM provider.",
                evidence={"activeProvider": active},
                fix_steps=[
                    FixStep(
                        label="Configure a provider",
                        command=(
                            "agentos providers configure "
                            f"{provider_id} --api-key {_API_KEY_PLACEHOLDER}"
                        ),
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]

    provider_id = str(active_row.get("providerId") or active or "unknown")
    if provider_id == "unknown":
        return [
            HealthFinding(
                id="provider.active.unidentified",
                severity="error",
                surface="provider",
                title="Active provider is unidentified",
                detail="The active provider row did not include a provider id.",
                evidence={
                    "activeProvider": active,
                    "knownProviders": known_provider_ids,
                    "model": active_row.get("model"),
                },
                fix_steps=[
                    FixStep(
                        label="Inspect provider status",
                        command="agentos providers status --json",
                    ),
                    FixStep(
                        label="Configure a provider",
                        command=(
                            "agentos providers configure openrouter "
                            f"--api-key {_API_KEY_PLACEHOLDER}"
                        ),
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    if not active_row.get("configured"):
        requires_api_key = bool(active_row.get("requiresApiKey"))
        api_key_configured = bool(active_row.get("apiKeyConfigured"))
        api_key_env = str(active_row.get("apiKeyEnv") or "")
        evidence = {
            "providerId": provider_id,
            "requiresApiKey": requires_api_key,
            "apiKeyEnv": api_key_env,
            "apiKeyConfigured": api_key_configured,
            "baseUrlConfigured": bool(active_row.get("baseUrlConfigured")),
        }
        detail = f"{provider_id} is active but missing required configuration."
        fix_steps = [
            FixStep(
                label="Configure provider",
                command=(
                    f"agentos providers configure {provider_id} --api-key {_API_KEY_PLACEHOLDER}"
                ),
            ),
            FixStep(label="Restart gateway", command="agentos gateway restart"),
        ]
        if requires_api_key and api_key_env and not api_key_configured:
            detail = (
                f"{provider_id} is active, but environment variable {api_key_env} "
                "is not set or is not visible to the gateway."
            )
            fix_steps.insert(
                0,
                FixStep(
                    label="Set provider environment variable",
                    detail=(f"Set {api_key_env} in the gateway environment, then restart AgentOS."),
                ),
            )
        findings.append(
            HealthFinding(
                id="provider.active.not_configured",
                severity="error",
                surface="provider",
                title="Active provider is not configured",
                detail=detail,
                evidence=evidence,
                fix_steps=fix_steps,
                restart_required=True,
            )
        )
    elif not active_row.get("buildable"):
        findings.append(
            HealthFinding(
                id="provider.active.not_buildable",
                severity="error",
                surface="provider",
                title="Active provider cannot be built",
                detail=str(active_row.get("error") or "Provider construction failed."),
                evidence={"providerId": provider_id, "model": active_row.get("model")},
                fix_steps=[
                    FixStep(
                        label="Inspect provider status",
                        command="agentos providers status --json",
                    ),
                    FixStep(
                        label="Update provider config",
                        command=f"agentos providers configure {provider_id}",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        )
    else:
        findings.append(
            HealthFinding(
                id="provider.active.ready",
                severity="ok",
                surface="provider",
                title="Active provider ready",
                detail=f"{provider_id} is configured and buildable.",
                evidence={"providerId": provider_id, "model": active_row.get("model")},
            )
        )
    findings.extend(_cli_provider_findings(provider_id, active_row))
    findings.extend(_circuit_breaker_findings(provider_id, active_row))
    return findings


def _cli_provider_findings(provider_id: str, active_row: dict[str, Any]) -> list[HealthFinding]:
    """Findings for a subscription CLI provider: binary present, logged in."""
    cli = active_row.get("cli")
    if not isinstance(cli, dict):
        return []
    command = str(cli.get("command") or provider_id)
    login_hint = str(cli.get("loginHint") or "")
    evidence = {
        "providerId": provider_id,
        "command": command,
        "version": cli.get("version") or "",
        "loggedIn": cli.get("loggedIn"),
    }
    if not cli.get("found"):
        return [
            HealthFinding(
                id="provider.cli.binary_missing",
                severity="error",
                surface="provider",
                title="Provider CLI is not installed",
                detail=(
                    f"{provider_id} runs turns on the `{command}` CLI, which was not "
                    "found on the gateway's PATH."
                ),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Install the CLI",
                        detail=(
                            f"Install `{command}` for the user the gateway runs as, or set "
                            f"[cli_providers.{provider_id}].command to its full path."
                        ),
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
            )
        ]
    if cli.get("loggedIn") is False:
        return [
            HealthFinding(
                id="provider.cli.not_logged_in",
                severity="error",
                surface="provider",
                title="Provider CLI is not logged in",
                detail=(
                    f"`{command}` is installed but reports no login, so {provider_id} "
                    "turns will fail."
                ),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Log in to the CLI",
                        command=login_hint or None,
                        detail="Run it as the user the gateway runs as.",
                    ),
                ],
            )
        ]
    return []


def _circuit_breaker_findings(
    provider_id: str,
    active_row: dict[str, Any],
) -> list[HealthFinding]:
    """Report the active provider's failover breaker when it is not closed."""
    breaker = active_row.get("circuitBreaker")
    if not isinstance(breaker, dict):
        return []
    state = str(breaker.get("state") or "closed")
    if state == "closed":
        return []
    failures = _int_from_payload(breaker, "consecutiveFailures")
    threshold = _int_from_payload(breaker, "failureThreshold")
    evidence = {
        "providerId": provider_id,
        "state": state,
        "consecutiveFailures": failures,
        "failureThreshold": threshold,
        "cooldownRemainingSeconds": breaker.get("cooldownRemainingSeconds"),
        "lastFailureKind": str(breaker.get("lastFailureKind") or ""),
        "lastFailureReason": str(breaker.get("lastFailureReason") or ""),
    }
    if state == "half_open":
        return [
            HealthFinding(
                id="provider.circuit.half_open",
                severity="info",
                readiness_impact="optional",
                surface="provider",
                title="Active provider is being probed after a cooldown",
                detail=(
                    f"{provider_id} tripped its failover circuit breaker and is now "
                    "serving a single probe request. A successful turn closes the "
                    "breaker; another failure re-opens it with a longer cooldown."
                ),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Inspect provider status",
                        command="agentos providers status --json",
                    )
                ],
            )
        ]
    remaining = breaker.get("cooldownRemainingSeconds")
    cooldown_text = ""
    if isinstance(remaining, int | float) and remaining > 0:
        cooldown_text = f" Turns skip it for another {round(float(remaining))}s."
    return [
        HealthFinding(
            id="provider.circuit.open",
            severity="warn",
            readiness_impact="degrades",
            surface="provider",
            title="Active provider is in failover cooldown",
            detail=(
                f"{provider_id} failed {failures} consecutive health checks "
                f"(threshold {threshold}), so its circuit breaker is open."
                f"{cooldown_text} Turns run on the fallback chain until it recovers."
            ),
            evidence=evidence,
            fix_steps=[
                FixStep(
                    label="Inspect provider status",
                    command="agentos providers status --json",
                ),
                FixStep(
                    label="Check the provider's own status page",
                    detail=(
                        "The breaker re-probes automatically; it only stays open "
                        "while the provider keeps failing."
                    ),
                ),
            ],
        )
    ]


def evaluate_memory(payload: dict[str, Any]) -> list[HealthFinding]:
    if "status" not in payload:
        return _diagnostic_incomplete(
            "memory",
            expected_key="status",
            inspect_command="agentos memory status --deep --json",
        )

    findings: list[HealthFinding] = []
    status = str(payload.get("status") or "unknown")
    if status in {"error", "unavailable"}:
        # Core turns can still run without memory; treat this as capability loss
        # rather than global readiness failure.
        findings.append(
            HealthFinding(
                id="memory.status.error",
                severity="error",
                readiness_impact="degrades",
                surface="memory",
                title="Memory backend unavailable",
                detail=str(payload.get("error") or "Memory backend is not usable."),
                evidence={"backend": payload.get("backend"), "status": status},
                fix_steps=[
                    FixStep(
                        label="Inspect memory",
                        command="agentos memory status --deep --json",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        )
    elif status == "degraded":
        findings.append(
            HealthFinding(
                id="memory.status.degraded",
                severity="warn",
                surface="memory",
                title="Memory is degraded",
                detail="Memory is available but one or more retrieval components are degraded.",
                evidence={
                    "backend": payload.get("backend"),
                    "vecAvailable": bool(payload.get("vecAvailable")),
                    "ftsAvailable": bool(payload.get("ftsAvailable")),
                },
                fix_steps=[
                    FixStep(
                        label="Inspect memory",
                        command="agentos memory status --deep --json",
                    )
                ],
            )
        )
    elif status in {"ok", "ready", "healthy"}:
        findings.append(
            HealthFinding(
                id="memory.status.ready",
                severity="ok",
                surface="memory",
                title="Memory ready",
                detail="Memory backend reported a healthy status.",
                evidence={"backend": payload.get("backend"), "status": status},
            )
        )
    else:
        findings.append(
            HealthFinding(
                id="memory.status.unknown",
                severity="warn",
                surface="memory",
                title="Memory status is unknown",
                detail="Memory diagnostics returned an unrecognized status.",
                evidence={"backend": payload.get("backend"), "status": status},
                fix_steps=[
                    FixStep(
                        label="Inspect memory",
                        command="agentos memory status --deep --json",
                    )
                ],
            )
        )

    pending = _int_from_payload(payload, "pendingRepairCount", "pendingRepairs")
    if pending:
        findings.append(
            HealthFinding(
                id="memory.repair.pending",
                severity="warn",
                surface="memory",
                title="Memory from earlier sessions did not land",
                detail=(
                    f"{pending} session(s) recorded memory that was never written. "
                    "Automatic repair was removed; the raw transcripts are still "
                    "on disk if the content matters."
                ),
                evidence={"pendingRepairCount": pending},
                fix_steps=[
                    FixStep(
                        label="Inspect the archived transcripts",
                        command="agentos memory raw-fallbacks list --json",
                    ),
                ],
            )
        )
    return findings


def evaluate_logs(payload: dict[str, Any]) -> list[HealthFinding]:
    raw_file_log = payload.get("gateway_file_log")
    if not isinstance(raw_file_log, dict):
        return [
            HealthFinding(
                id="logs.diagnostic.incomplete",
                severity="warn",
                readiness_impact="degrades",
                surface="logs",
                title="Log diagnostics are incomplete",
                detail=(
                    "Log diagnostics did not include gateway_file_log, "
                    "so the logging state could not be interpreted."
                ),
                evidence={"keys": sorted(str(key) for key in payload.keys())},
                fix_steps=[
                    FixStep(label="Inspect diagnostics", command="agentos diagnostics status"),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]

    file_log = raw_file_log
    if not file_log.get("enabled"):
        return [
            HealthFinding(
                id="logs.gateway_file_log.disabled",
                severity="info",
                surface="logs",
                title="Gateway file logging is disabled",
                detail=(
                    "Persistent gateway file logging is optional, but it makes runtime "
                    "failures easier to diagnose after the fact."
                ),
                evidence={
                    "enabled": False,
                    "path": file_log.get("path"),
                },
                fix_steps=[
                    FixStep(
                        label="Persist file logging",
                        command="agentos config set log_file_enabled true",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    if (
        file_log.get("enabled")
        and not file_log.get("exists")
        and not file_log.get("active_tail_path_exists")
    ):
        return [
            HealthFinding(
                id="logs.gateway_file_log.missing",
                severity="warn",
                surface="logs",
                title="Gateway file log is not present",
                detail="Debug logging is configured, but no active log file was found.",
                evidence={"path": file_log.get("path")},
                fix_steps=[
                    FixStep(label="Inspect diagnostics", command="agentos diagnostics status"),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    return [
        HealthFinding(
            id="logs.gateway_file_log.ready",
            severity="ok",
            surface="logs",
            title="Gateway logs available",
            detail="Gateway log configuration is readable.",
            evidence={"path": file_log.get("path"), "enabled": bool(file_log.get("enabled"))},
        )
    ]


def evaluate_search(payload: dict[str, Any]) -> list[HealthFinding]:
    if "provider" not in payload and "activeProvider" not in payload:
        return _diagnostic_incomplete(
            "search",
            expected_key="provider or activeProvider",
            inspect_command="agentos search status --json",
        )

    configured_provider = str(payload.get("provider") or payload.get("activeProvider") or "")
    provider = configured_provider or "unknown"
    if configured_provider and not payload.get("unknownProvider"):
        missing_keys = [
            key for key in ("configured", "runtimeSupported", "buildable") if key not in payload
        ]
        if missing_keys:
            return _diagnostic_incomplete(
                "search",
                expected_key=", ".join(missing_keys),
                inspect_command="agentos search status --json",
            )
    configured = bool(payload.get("configured"))
    buildable = bool(payload.get("buildable"))
    runtime_supported = bool(payload.get("runtimeSupported"))
    requires_api_key = bool(payload.get("requiresApiKey"))
    api_key_configured = bool(payload.get("apiKeyConfigured"))
    api_key_env = str(payload.get("apiKeyEnv") or "")
    evidence = {
        "provider": provider,
        "activeProvider": payload.get("activeProvider"),
        "runtimeSupported": runtime_supported,
        "requiresApiKey": requires_api_key,
        "apiKeyEnv": api_key_env,
        "apiKeyConfigured": api_key_configured,
        "fallbackPolicy": payload.get("fallbackPolicy"),
        "maxResults": payload.get("maxResults"),
        "proxyConfigured": payload.get("proxyConfigured"),
        "useEnvProxy": payload.get("useEnvProxy"),
        "diagnostics": payload.get("diagnostics"),
    }
    configure_command = f"agentos configure search --search-provider {provider}"
    if requires_api_key:
        configure_command = f"{configure_command} --api-key {_API_KEY_PLACEHOLDER}"

    if not configured_provider:
        return [
            HealthFinding(
                id="search.provider.disabled",
                severity="info",
                surface="search",
                title="Search provider is not configured",
                detail=(
                    "Web search is not configured. AgentOS can run, but web "
                    "research tools are unavailable until a provider is selected."
                ),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Configure search",
                        command="agentos configure search --search-provider duckduckgo",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]

    if payload.get("unknownProvider"):
        return [
            HealthFinding(
                id="search.provider.unknown",
                severity="warn",
                surface="search",
                title="Search provider is unknown",
                detail=(
                    f"{provider} is selected for web search, but this AgentOS "
                    "build does not recognize it."
                ),
                evidence={**evidence, "error": payload.get("error")},
                fix_steps=[
                    FixStep(
                        label="List search providers",
                        command="agentos search list --json",
                    ),
                    FixStep(
                        label="Choose supported provider",
                        command="agentos configure search --search-provider duckduckgo",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]

    if not runtime_supported:
        return [
            HealthFinding(
                id="search.provider.unsupported",
                severity="warn",
                surface="search",
                title="Search provider is not supported by this runtime",
                detail=f"{provider} is selected, but it is not supported in the current runtime.",
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="List search providers",
                        command="agentos search list --json",
                    ),
                    FixStep(
                        label="Choose supported provider",
                        command="agentos configure search --search-provider duckduckgo",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    if not configured:
        detail = f"{provider} is selected for web search but is missing required configuration."
        fix_steps = [
            FixStep(label="Configure search", command=configure_command),
            FixStep(
                label="Inspect search status",
                command=f"agentos search status {provider} --json",
            ),
            FixStep(label="Restart gateway", command="agentos gateway restart"),
        ]
        if requires_api_key and api_key_env and not api_key_configured:
            detail = (
                f"{provider} is selected for web search, but environment "
                f"variable {api_key_env} is not set or is not visible to the gateway."
            )
            fix_steps.insert(
                0,
                FixStep(
                    label="Set search environment variable",
                    detail=(f"Set {api_key_env} in the gateway environment, then restart AgentOS."),
                ),
            )
        return [
            HealthFinding(
                id="search.provider.not_configured",
                severity="warn",
                surface="search",
                title="Search provider is not configured",
                detail=detail,
                evidence=evidence,
                fix_steps=fix_steps,
                restart_required=True,
            )
        ]
    if not buildable:
        return [
            HealthFinding(
                id="search.provider.not_buildable",
                severity="warn",
                surface="search",
                title="Search provider cannot be built",
                detail=str(payload.get("error") or "Search provider construction failed."),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Inspect search status",
                        command=f"agentos search status {provider} --json",
                    ),
                    FixStep(label="Reconfigure search", command=configure_command),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    return [
        HealthFinding(
            id="search.provider.ready",
            severity="ok",
            surface="search",
            title="Search provider ready",
            detail=f"{provider} is configured and buildable.",
            evidence=evidence,
        )
    ]


def evaluate_browser(payload: dict[str, Any]) -> list[HealthFinding]:
    if "enabled" not in payload:
        return _diagnostic_incomplete(
            "browser",
            expected_key="enabled",
            inspect_command="agentos doctor --json",
        )
    enabled = bool(payload.get("enabled"))
    binary_present = bool(payload.get("binaryPresent"))
    evidence = {
        "enabled": enabled,
        "binaryPresent": binary_present,
        "binaryPath": payload.get("binaryPath"),
        "attachMode": payload.get("attachMode"),
    }
    attach_unconfirmed = bool(payload.get("attachMode")) and not payload.get(
        "attachConfirmed", True
    )
    if not enabled:
        return [
            HealthFinding(
                id="browser.disabled",
                severity="info",
                surface="browser",
                title="Browser automation is disabled",
                detail=(
                    "The browser tool is turned off (browser.enabled = false). "
                    "AgentOS runs fine without it; the agent cannot drive a browser."
                ),
                evidence=evidence,
            )
        ]
    if not binary_present:
        return [
            HealthFinding(
                id="browser.binary.missing",
                severity="info",
                surface="browser",
                title="agent-browser is not installed",
                detail=(
                    "Browser automation is enabled but the agent-browser binary "
                    "was not found, so the browser tool stays hidden from the model."
                ),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Install agent-browser",
                        command="npm install -g agent-browser && agent-browser install",
                    ),
                ],
            )
        ]
    if attach_unconfirmed:
        return [
            HealthFinding(
                id="browser.attach.unconfirmed",
                severity="warn",
                surface="browser",
                title="Browser attach mode is not confirmed",
                detail=(
                    "browser.cdp_port is set, so the agent would drive your running "
                    "Chrome, including its signed-in sessions. Until you consent, the "
                    "browser tool stays hidden from the model."
                ),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Consent to attach mode",
                        detail=(
                            "Set attach_confirmed = true under [browser] in the config, "
                            "then run agentos config reload. Or set cdp_port = 0 to use "
                            "the managed browser."
                        ),
                    ),
                ],
            )
        ]
    return [
        HealthFinding(
            id="browser.ready",
            severity="ok",
            surface="browser",
            title="Browser automation is ready",
            detail="agent-browser is installed and the browser tool is available.",
            evidence=evidence,
        )
    ]


def evaluate_image_generation(payload: dict[str, Any]) -> list[HealthFinding]:
    if "enabled" not in payload:
        return _diagnostic_incomplete(
            "image_generation",
            expected_key="enabled",
            inspect_command="agentos onboard status --json",
        )

    enabled = bool(payload.get("enabled"))
    if enabled:
        missing_keys = [key for key in ("configured", "status") if key not in payload]
        if missing_keys:
            return _diagnostic_incomplete(
                "image_generation",
                expected_key=", ".join(missing_keys),
                inspect_command="agentos onboard status --json",
            )
    configured = bool(payload.get("configured"))
    status = str(payload.get("status") or "unknown")
    provider = str(payload.get("provider") or "")
    primary = str(payload.get("primary") or "")
    if not provider and "/" in primary:
        provider = primary.split("/", 1)[0]
    provider = provider or "openai"
    api_key_env = str(payload.get("apiKeyEnv") or "")
    evidence = {
        "enabled": enabled,
        "configured": configured,
        "status": status,
        "provider": payload.get("provider"),
        "primary": primary,
        "source": payload.get("source"),
        "apiKeyEnv": api_key_env,
        "configPath": payload.get("configPath"),
    }

    if not enabled:
        return [
            HealthFinding(
                id="image_generation.disabled",
                severity="info",
                surface="image_generation",
                title="Image generation is disabled",
                detail="Image generation is optional and is currently disabled.",
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Enable image generation",
                        command=(
                            "agentos configure image-generation "
                            f"--image-provider {provider} --api-key {_API_KEY_PLACEHOLDER}"
                        ),
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    if configured and status == "ok":
        return [
            HealthFinding(
                id="image_generation.ready",
                severity="ok",
                surface="image_generation",
                title="Image generation ready",
                detail=f"{provider} image generation is configured.",
                evidence=evidence,
            )
        ]
    if status == "unknown":
        finding_id = "image_generation.provider.unknown"
        title = "Image generation provider is unknown"
        detail = "Image generation is enabled, but the provider reference is not recognized."
        recovery_provider = "openai"
        fix_steps = [
            FixStep(
                label="Configure image generation",
                command=(
                    "agentos configure image-generation "
                    f"--image-provider {recovery_provider} --api-key {_API_KEY_PLACEHOLDER}"
                ),
            ),
            FixStep(label="Inspect onboarding", command="agentos onboard status --json"),
            FixStep(label="Restart gateway", command="agentos gateway restart"),
        ]
    else:
        finding_id = "image_generation.credentials.missing"
        title = "Image generation credentials are missing"
        detail = "Image generation is enabled but missing usable provider credentials."
        recovery_provider = provider
        fix_steps = [
            FixStep(
                label="Configure image generation",
                command=(
                    "agentos configure image-generation "
                    f"--image-provider {recovery_provider} --api-key {_API_KEY_PLACEHOLDER}"
                ),
            ),
            FixStep(label="Inspect onboarding", command="agentos onboard status --json"),
            FixStep(label="Restart gateway", command="agentos gateway restart"),
        ]
        if api_key_env:
            detail = (
                "Image generation is enabled, but environment variable "
                f"{api_key_env} is not set or is not visible to the gateway."
            )
            fix_steps.insert(
                0,
                FixStep(
                    label="Set image environment variable",
                    detail=(f"Set {api_key_env} in the gateway environment, then restart AgentOS."),
                ),
            )
    return [
        HealthFinding(
            id=finding_id,
            severity="warn",
            surface="image_generation",
            title=title,
            detail=detail,
            evidence=evidence,
            fix_steps=fix_steps,
            restart_required=True,
        )
    ]


def _router_runtime_invalid_finding(
    payload: dict[str, Any], evidence: dict[str, Any]
) -> HealthFinding:
    """Pick an accurate finding for an invalid router runtime.

    ``runtimeInvalidReason`` (set by ``rpc_doctor``) distinguishes a genuinely
    missing local runtime asset (the pilot-v1 ML bundle) from purely judge-side
    failures (an unresolvable judge, or a judge whose provider has no
    credentials). Those judge conditions have nothing to do with local files, so
    they get their own id/title/fix_steps instead of misdirecting the operator
    at "missing assets" + "Restart gateway".
    """
    reason = str(payload.get("runtimeInvalidReason") or "assets")
    detail = str(payload.get("error") or "The configured router runtime is unavailable.")
    restart = FixStep(label="Restart gateway", command="agentos gateway restart")
    reconfigure = FixStep(
        label="Reconfigure recommended router",
        command="agentos configure router --router recommended",
    )
    disable = FixStep(
        label="Disable local router",
        command="agentos configure router --router disabled",
    )

    if reason == "assets_degraded":
        # The strategy is selected but its local model bundle is missing and
        # require_router_runtime is unset, so routing degrades to the default
        # tier on every turn (non-blocking: traffic still serves). Distinct from
        # "assets" (a hard raise under require_router_runtime) so the operator
        # sees the degraded-but-serving state, not a boot failure.
        return HealthFinding(
            id="router.runtime.degraded",
            severity="warn",
            surface="router",
            title="Router degraded",
            detail=detail,
            evidence=evidence,
            fix_steps=[
                FixStep(
                    label="Require the router runtime (fatal at boot if missing)",
                    detail=(
                        "Set agentos_router.require_router_runtime = true to fail fast "
                        "when the local model bundle is absent, or reinstall the router "
                        "bundle to restore local routing, then restart AgentOS."
                    ),
                ),
                reconfigure,
                restart,
            ],
            restart_required=True,
        )

    if reason == "credentials_missing":
        # A remote-credential strategy (Jev) has no API key: routing degrades
        # to the default tier on every turn (non-blocking). Nothing to do with
        # local files or the LLM judge.
        env_name = str(payload.get("credentialEnv") or "TYPESAFE_API_KEY")
        return HealthFinding(
            id="router.credentials.missing",
            severity="warn",
            surface="router",
            title="Router credentials missing",
            detail=detail,
            evidence=evidence,
            fix_steps=[
                FixStep(
                    label="Set the router API key",
                    detail=(
                        f"Run `agentos env set {env_name}` and paste the key at the prompt (or set "
                        "agentos_router.jev.api_key) and restart AgentOS, or switch "
                        "agentos_router.strategy back to pilot-v1."
                    ),
                ),
                reconfigure,
                restart,
            ],
            restart_required=True,
        )

    if reason == "judge_no_credentials":
        return HealthFinding(
            id="router.judge.no_credentials",
            severity="warn",
            surface="router",
            title="Router judge has no usable credentials",
            detail=detail,
            evidence=evidence,
            fix_steps=[
                FixStep(
                    label="Realign the judge with your provider",
                    detail=(
                        "Set agentos_router.judge_provider and judge_model to match "
                        "llm.provider, or align the router tier profile with it, then "
                        "restart AgentOS."
                    ),
                ),
                reconfigure,
                restart,
            ],
            restart_required=True,
        )

    if reason == "judge_unresolvable":
        return HealthFinding(
            id="router.judge.unresolvable",
            severity="warn",
            surface="router",
            title="Router judge could not be resolved",
            detail=detail,
            evidence=evidence,
            fix_steps=[
                FixStep(
                    label="Set an explicit judge model",
                    detail=(
                        "Set agentos_router.judge_model (and judge_provider if it "
                        "differs from llm.provider's default), or configure a tier "
                        "profile with a usable text tier, then restart AgentOS."
                    ),
                ),
                reconfigure,
                restart,
            ],
            restart_required=True,
        )

    if reason == "judge_base_url_requires_model":
        return HealthFinding(
            id="router.judge.base_url_requires_model",
            severity="warn",
            surface="router",
            title="Router local judge endpoint is ignored",
            detail=detail,
            evidence=evidence,
            fix_steps=[
                FixStep(
                    label="Set an explicit judge model for the local endpoint",
                    detail=(
                        "judge_base_url is only used with an explicit judge_model. "
                        "Set agentos_router.judge_model to the local endpoint's model "
                        "id, or clear judge_base_url to route the judge on your cloud "
                        "provider, then restart AgentOS."
                    ),
                ),
                reconfigure,
                restart,
            ],
            restart_required=True,
        )

    # Default / "assets": a genuinely missing local router runtime asset.
    return HealthFinding(
        id="router.runtime.missing",
        severity="warn",
        surface="router",
        title="Router runtime assets are missing",
        detail=detail,
        evidence=evidence,
        fix_steps=[disable, reconfigure, restart],
        restart_required=True,
    )


def _router_tier_provider_mismatch_findings(
    payload: dict[str, Any],
) -> list[HealthFinding]:
    """Flag enabled-router tiers that declare a provider other than llm.provider.

    Routing is single-provider: the runtime builds one client from
    ``llm.provider``; tier ``provider`` values are metadata and never build a
    client, so a mismatched tier silently misroutes (the engine degrades such
    routes to ``llm.model`` on local providers). Providers are compared after
    strip/lower normalization; tiers without a provider value do not participate.
    """
    llm_provider = str(payload.get("llmProvider") or "").strip()
    tier_providers = payload.get("tierProviders")
    if not llm_provider or not isinstance(tier_providers, dict):
        return []
    normalized_llm = llm_provider.lower()
    mismatched: dict[str, str] = {}
    for tier_name, provider in tier_providers.items():
        tier_provider = str(provider or "").strip()
        if tier_provider and tier_provider.lower() != normalized_llm:
            mismatched[str(tier_name)] = tier_provider
    if not mismatched:
        return []
    return [
        HealthFinding(
            id="router.tiers.provider_mismatch",
            severity="warn",
            surface="router",
            title="Router tiers point at a different provider",
            detail=(
                f"{len(mismatched)} router tier(s) declare a provider other than "
                f"llm.provider ({llm_provider}). Tiers only select the model — "
                "requests always go through llm.provider, so mismatched tiers "
                "are silently degraded to llm.model on local providers."
            ),
            evidence={"llmProvider": llm_provider, "mismatchedTiers": mismatched},
            fix_steps=[
                FixStep(
                    label="Align tier providers with llm.provider",
                    detail=(
                        "Point the mismatched tiers' provider and model at models "
                        f"served by llm.provider ({llm_provider}), or remove the "
                        "custom tiers to fall back to the built-in profile."
                    ),
                ),
                FixStep(label="Restart gateway", command="agentos gateway restart"),
            ],
            restart_required=True,
        )
    ]


def evaluate_router(payload: dict[str, Any]) -> list[HealthFinding]:
    if "enabled" not in payload:
        return _diagnostic_incomplete(
            "router",
            expected_key="enabled",
            inspect_command="agentos diagnostics status",
        )

    enabled = bool(payload.get("enabled"))
    if enabled:
        missing_keys = [key for key in ("runtimeValid", "rolloutPhase") if key not in payload]
        if missing_keys:
            return _diagnostic_incomplete(
                "router",
                expected_key=", ".join(missing_keys),
                inspect_command="agentos diagnostics status",
            )
    rollout_phase = str(payload.get("rolloutPhase") or "unknown")
    strategy = str(payload.get("strategy") or "unknown")
    tier_profile = str(payload.get("tierProfile") or "custom")
    runtime_valid = bool(payload.get("runtimeValid"))
    evidence = {
        "enabled": enabled,
        "rolloutPhase": rollout_phase,
        "strategy": strategy,
        "tierProfile": tier_profile,
        "defaultTier": payload.get("defaultTier"),
        "runtimeValid": runtime_valid,
        "runtimeInvalidReason": payload.get("runtimeInvalidReason"),
    }

    if not enabled:
        return [
            HealthFinding(
                id="router.disabled",
                severity="info",
                surface="router",
                title="Router is disabled",
                detail="Local model routing is optional and is currently disabled.",
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Enable recommended router",
                        command="agentos configure router --router recommended",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    # Router is enabled from here on: append the tier/provider mismatch finding
    # (if any) to whichever primary finding applies — the mismatch is an
    # independent config problem that must not be masked by runtime state.
    mismatch_findings = _router_tier_provider_mismatch_findings(payload)
    if not runtime_valid:
        return [_router_runtime_invalid_finding(payload, evidence), *mismatch_findings]
    if rollout_phase not in {"full", "observe"}:
        return [
            HealthFinding(
                id="router.rollout_phase.unknown",
                severity="warn",
                surface="router",
                title="Router rollout phase needs review",
                detail=f"Router rollout phase {rollout_phase} is not recognized.",
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Reconfigure recommended router",
                        command="agentos configure router --router recommended",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            ),
            *mismatch_findings,
        ]
    if rollout_phase != "full":
        return [
            HealthFinding(
                id="router.observe_only",
                severity="info",
                surface="router",
                title="Router is not active for turns",
                detail=(
                    f"Router rollout phase is {rollout_phase}; turns use the configured "
                    "provider path."
                ),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Enable router for turns",
                        command="agentos configure router --router recommended",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            ),
            *mismatch_findings,
        ]
    return [
        HealthFinding(
            id="router.ready",
            severity="ok",
            surface="router",
            title="Router ready",
            detail=f"{strategy} router is active with {tier_profile} profile.",
            evidence=evidence,
        ),
        *mismatch_findings,
    ]


def evaluate_memory_embedding(payload: dict[str, Any]) -> list[HealthFinding]:
    if "status" not in payload:
        return _diagnostic_incomplete(
            "memory_embedding",
            expected_key="status",
            inspect_command="agentos memory status --deep --json",
        )

    status = str(payload.get("status") or "unknown")
    if status in {"ok", "ready", "healthy", "fts_only"} and "effectiveProvider" not in payload:
        return _diagnostic_incomplete(
            "memory_embedding",
            expected_key="effectiveProvider",
            inspect_command="agentos memory status --deep --json",
        )
    requested = str(payload.get("requestedProvider") or "auto")
    effective = str(payload.get("effectiveProvider") or "none")
    model = str(payload.get("model") or "")
    evidence = {
        "status": status,
        "requestedProvider": requested,
        "effectiveProvider": effective,
        "model": model,
        "retrievalMode": payload.get("retrievalMode"),
        "reason": payload.get("reason"),
    }

    if status in {"error", "config_error", "invalid"}:
        return [
            HealthFinding(
                id="memory_embedding.config.error",
                severity="warn",
                surface="memory_embedding",
                title="Memory embedding configuration needs attention",
                detail=str(payload.get("error") or "Memory embedding configuration is invalid."),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Configure memory embeddings",
                        command=(
                            "agentos configure memory-embedding "
                            f"--memory-provider openai --api-key {_API_KEY_PLACEHOLDER}"
                        ),
                    ),
                    FixStep(
                        label="Inspect memory deeply",
                        command="agentos memory status --deep --json",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    if effective == "none":
        return [
            HealthFinding(
                id="memory_embedding.fts_only",
                severity="info",
                surface="memory_embedding",
                title="Memory embeddings are using FTS-only mode",
                detail="Vector memory is optional; retrieval is currently limited to text search.",
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Configure local embeddings",
                        command=(
                            "agentos configure memory-embedding "
                            f"--memory-provider local --onnx-dir {_ONNX_DIR_PLACEHOLDER}"
                        ),
                    ),
                    FixStep(
                        label="Configure remote embeddings",
                        command=(
                            "agentos configure memory-embedding "
                            f"--memory-provider openai --api-key {_API_KEY_PLACEHOLDER}"
                        ),
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    if status not in {"ok", "ready", "healthy"}:
        return [
            HealthFinding(
                id="memory_embedding.status.unknown",
                severity="warn",
                surface="memory_embedding",
                title="Memory embedding status needs review",
                detail=(
                    f"Memory embeddings reported status {status}; vector retrieval "
                    "should be inspected before treating it as ready."
                ),
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Inspect memory deeply",
                        command="agentos memory status --deep --json",
                    ),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    return [
        HealthFinding(
            id="memory_embedding.ready",
            severity="ok",
            surface="memory_embedding",
            title="Memory embeddings ready",
            detail=f"{effective} embeddings are selected for memory retrieval.",
            evidence=evidence,
        )
    ]


def channel_admission_findings(rows: list[dict[str, Any]]) -> list[HealthFinding]:
    """Warn about enabled channels that admit no inbound sender at all.

    Discord, Slack and MS Teams admit only senders listed in
    ``allowed_user_ids`` or paired through ``pairing_enabled``. With neither the
    channel fails closed: it connects and can send, but refuses every message,
    slash command and approval button. ``rows`` are ``channels.status`` rows;
    only their ``name``, ``type``, ``enabled`` and ``admission`` keys are read.
    """
    findings: list[HealthFinding] = []
    for row in rows:
        admission = row.get("admission")
        if row.get("enabled") is False or not isinstance(admission, dict):
            continue
        if admission.get("mode") != "closed":
            continue
        name = str(row.get("name") or "unnamed")
        name_arg = _command_arg(name)
        findings.append(
            HealthFinding(
                id=f"channel.{name}.admission_closed",
                severity="warn",
                surface="channels",
                title=f"Channel {name} admits no senders",
                detail=(
                    "Neither allowed_user_ids nor pairing_enabled is set, so every "
                    "inbound message, slash command and approval button on this "
                    "channel is refused. List the platform user ids allowed to use the "
                    "bot, or enable pairing and approve each user's code. See "
                    "docs/channels.md#sender-admission."
                ),
                evidence={"name": name, "type": row.get("type"), "admission": admission},
                fix_steps=[
                    FixStep(
                        label="Allow specific users",
                        command=(
                            f"agentos channels edit {name_arg} --field allowed_user_ids=USER_ID"
                        ),
                        detail="Replace USER_ID with a comma-separated list of platform ids.",
                    ),
                    FixStep(
                        label="Or enable pairing",
                        command=(f"agentos channels edit {name_arg} --field pairing_enabled=true"),
                        detail=(
                            "A user who DMs the bot gets a code; approve it with "
                            f"agentos channels pairing approve {name_arg} CODE."
                        ),
                    ),
                ],
                restart_required=True,
            )
        )
    return findings


#: Channel types that put Approve / Deny buttons on a setup proposal's card.
SETUP_BUTTON_CHANNEL_TYPES = frozenset({"telegram", "slack", "discord"})
#: Channel types without buttons that accept the one-time code command instead.
SETUP_CODE_CHANNEL_TYPES = frozenset({"email"})


_SETUP_APPROVER_ID = {
    # A user id, never a chat id: a Telegram group id is negative, a Slack channel id starts
    # with C or G, and a card sent to one of those would land in a shared conversation.
    "telegram": re.compile(r"\d{1,20}"),
    "slack": re.compile(r"[UW][A-Z0-9]{2,}"),
    "discord": re.compile(r"\d{15,25}"),
    "email": re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+"),
}


def valid_setup_approver_id(kind: str, value: str) -> bool:
    """Whether *value* has the shape of a user id on a *kind* channel."""
    pattern = _SETUP_APPROVER_ID.get(kind)
    return pattern is not None and pattern.fullmatch(value) is not None


def _is_admitted_sender(
    entry: dict[str, Any], sender: str, paired: Callable[[str, str], bool | None]
) -> bool:
    """Whether *sender* passes the channel's own sender admission.

    ``True`` also when that cannot be told: a pairing store that failed to answer is not
    evidence that the sender is refused, and a warning built on it would be a false one.
    """
    kind = entry.get("type")
    if kind == "email":
        return sender.lower() in {
            str(item).strip().lower() for item in entry.get("allowed_senders") or ()
        }
    if sender in {str(item).strip() for item in entry.get("allowed_user_ids") or ()}:
        return True
    pairing = kind == "telegram" or entry.get("pairing_enabled") is True
    if not pairing:
        return False
    answer = paired(str(entry.get("name") or ""), sender)
    return answer is None or answer


def pairing_grant_lookup() -> Callable[[str, str], bool | None]:
    """A ``paired(channel, sender)`` check over the shared pairing store.

    ``None`` when the store cannot be read: the caller must not take that for "not paired".
    """
    from agentos.channel_pairing import ChannelPairingStore, PairingStoreError

    store = ChannelPairingStore()

    def paired(channel: str, sender: str) -> bool | None:
        try:
            return store.admission(channel, sender) is not None
        except PairingStoreError:
            return None

    return paired


def setup_approver_findings(
    entries: list[dict[str, Any]], *, paired: Callable[[str, str], bool | None]
) -> list[HealthFinding]:
    """Warn about ``setup_approvers`` that cannot work as written.

    *entries* are the channel entries as plain dicts; *paired* says whether a
    sender holds a pairing grant on a channel. Three findings, each per channel:

    * ``setup_approvers_unsupported``: the type has neither buttons nor the
      one-time code command, so the list does nothing;
    * ``setup_approvers_no_buttons``: the type has no buttons (email); the
      approver must use ``/approve-setup <id> <code>`` with a code from the console;
    * ``setup_approver_not_admitted``: an approver is not an admitted sender of
      the channel, so every press and command from them is refused.
    """
    findings: list[HealthFinding] = []
    for entry in entries:
        approvers = [str(item) for item in entry.get("setup_approvers") or ()]
        if not approvers or entry.get("enabled") is False:
            continue
        name = str(entry.get("name") or "unnamed")
        kind = str(entry.get("type") or "")
        evidence: dict[str, Any] = {"name": name, "type": kind, "approvers": approvers}
        if kind not in SETUP_BUTTON_CHANNEL_TYPES | SETUP_CODE_CHANNEL_TYPES:
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.setup_approvers_unsupported",
                    severity="warn",
                    surface="channels",
                    title=f"Channel {name} cannot approve setup proposals",
                    detail=(
                        f"setup_approvers is set on a {kind} channel, which has neither "
                        "approval buttons nor the /approve-setup command. The list is ignored; "
                        "approve setup proposals in the console or on a Telegram, Slack or "
                        "Discord channel."
                    ),
                    evidence=evidence,
                    fix_steps=[
                        FixStep(
                            label="Clear the list",
                            command=f"agentos channels edit {_command_arg(name)} "
                            "--field setup_approvers=",
                        )
                    ],
                )
            )
            continue
        if kind in SETUP_CODE_CHANNEL_TYPES:
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.setup_approvers_no_buttons",
                    severity="info",
                    surface="channels",
                    title=f"Channel {name} has no approval buttons",
                    detail=(
                        f"A {kind} channel cannot show Approve / Deny buttons. An approver "
                        "sends `/approve-setup <proposal id> <code>` in a direct message; the "
                        "one-time code is shown only in the console, never on the channel."
                    ),
                    evidence=evidence,
                )
            )
        malformed = [item for item in approvers if not valid_setup_approver_id(kind, item)]
        if malformed:
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.setup_approver_invalid_id",
                    severity="warn",
                    surface="channels",
                    title=f"Channel {name} has setup approvers that are not user ids",
                    detail=(
                        "A setup approver must be a person's user id on this platform, not a "
                        "group, channel or chat id. The gateway never sends a card to these: "
                        + ", ".join(malformed)
                        + "."
                    ),
                    evidence={**evidence, "invalid": malformed},
                )
            )
        missing = [item for item in approvers if not _is_admitted_sender(entry, item, paired)]
        if missing:
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.setup_approver_not_admitted",
                    severity="warn",
                    surface="channels",
                    title=f"Channel {name} has setup approvers it does not admit",
                    detail=(
                        "These setup approvers are not admitted senders of the channel, so "
                        "every button press and command from them is refused: "
                        + ", ".join(missing)
                        + ". Admit them (allowed_user_ids, allowed_senders or a pairing "
                        "grant) or remove them from setup_approvers."
                    ),
                    evidence={**evidence, "notAdmitted": missing},
                    fix_steps=[
                        FixStep(
                            label="Show who is admitted",
                            command=f"agentos channels status {_command_arg(name)} --json",
                        )
                    ],
                )
            )
    return findings


_UNBIND_FLAGS: tuple[tuple[str, str], ...] = (
    ("--account", "account"),
    ("--peer-kind", "peerKind"),
    ("--peer", "peerId"),
    ("--guild", "guildId"),
    ("--team", "teamId"),
)


def _unbind_command(binding: dict[str, Any], *, by_index: bool = False) -> str:
    summary = binding["summary"]
    match = summary["match"]
    parts = ["agentos agents unbind"]
    if by_index:
        # The match and agent flags guard the index: a stale one fails.
        parts.append(f"--index {int(summary['index'])}")
    parts += [
        f"--agent {_command_arg(summary['agentId'])}",
        f"--channel {_command_arg(match['channel'])}",
    ]
    for flag, key in _UNBIND_FLAGS:
        value = match.get(key)
        if value is not None:
            parts.append(f"{flag} {_command_arg(value)}")
    return " ".join(parts)


def _remove_binding_step(binding: dict[str, Any]) -> FixStep:
    return FixStep(
        label=f"Remove the binding for {binding['description']}",
        command=_unbind_command(binding),
    )


def agent_binding_findings(
    *,
    agents: list[dict[str, Any]],
    bindings: list[dict[str, Any]],
    channels: list[dict[str, Any]],
    shadowed: list[tuple[int, int]],
    pending: bool = False,
) -> list[HealthFinding]:
    """Routing problems in ``[[bindings]]`` and channel entries' ``agent_id``.

    Read from config alone, so the CLI reports them with or without a running
    gateway. None of them stops a message: a binding to an unknown or disabled
    agent falls back to the channel entry's ``agent_id``, and an entry naming
    an unknown agent answers with default settings, as it always has.
    *pending* means the running gateway routes with other bindings than these
    (set from ``doctor.status``): they apply after a restart.

    Plain data built by ``agentos.gateway.bindings.binding_doctor_rows``:
    ``agents`` rows carry ``id`` and ``enabled``; ``bindings`` rows, in config
    order, carry ``summary`` (the binding's wire form) and ``description``;
    ``channels`` rows carry ``name``, ``type``, ``enabled`` and the normalized
    ``agentId``; ``shadowed`` holds ``(shadowed index, winning index)`` pairs.
    """
    known = {"main", *(str(a["id"]) for a in agents)}
    disabled = {str(a["id"]) for a in agents if not a.get("enabled", True)}
    findings: list[HealthFinding] = []

    def agent_of(binding: dict[str, Any]) -> str:
        return str(binding["summary"]["agentId"])

    def match_of(binding: dict[str, Any]) -> dict[str, Any]:
        return dict(binding["summary"]["match"])

    unknown_bindings = [b for b in bindings if agent_of(b) not in known]
    unknown_entries = [e for e in channels if e["agentId"] not in known]
    if unknown_bindings or unknown_entries:
        ids = sorted(
            {agent_of(b) for b in unknown_bindings} | {e["agentId"] for e in unknown_entries}
        )
        steps = [
            FixStep(label=f"Create agent {agent_id}", command=f"agentos agents add {agent_id}")
            for agent_id in ids
        ]
        steps += [_remove_binding_step(b) for b in unknown_bindings]
        steps += [
            FixStep(
                label=f"Point channel {e['name']} at main",
                command=f"agentos channels edit {_command_arg(e['name'])} --field agent_id=main",
            )
            for e in unknown_entries
        ]
        findings.append(
            HealthFinding(
                id="agents.binding.unknown_agent",
                severity="warn",
                surface="agents",
                title="Routing names an agent that does not exist",
                detail=(
                    f"Routing names {', '.join(ids)}, which no [[agents]] entry defines. "
                    "Chats a binding sends there stay with the channel entry's agent_id; "
                    "a channel entry naming it runs with default settings (model, tools, "
                    "workspace). Create the agent or change the routing. "
                    "See docs/agents.md#routing."
                ),
                evidence={
                    "agentIds": ids,
                    "bindings": [b["summary"] for b in unknown_bindings],
                    "channels": [e["name"] for e in unknown_entries],
                },
                fix_steps=steps,
                restart_required=True,
            )
        )

    disabled_bindings = [b for b in bindings if agent_of(b) in disabled]
    disabled_entries = [e for e in channels if e["agentId"] in disabled]
    if disabled_bindings or disabled_entries:
        ids = sorted(
            {agent_of(b) for b in disabled_bindings} | {e["agentId"] for e in disabled_entries}
        )
        findings.append(
            HealthFinding(
                id="agents.binding.disabled_agent",
                severity="warn",
                surface="agents",
                title="Routing names a disabled agent",
                detail=(
                    f"Routing names {', '.join(ids)}, which is disabled. Chats a binding "
                    "sends there stay with the channel entry's agent_id; a channel entry "
                    "naming it answers without its per-agent settings. Enable it "
                    "(enabled = true in its [[agents]] entry) or route the chats elsewhere."
                ),
                evidence={
                    "agentIds": ids,
                    "bindings": [b["summary"] for b in disabled_bindings],
                    "channels": [e["name"] for e in disabled_entries],
                },
                fix_steps=[_remove_binding_step(b) for b in disabled_bindings],
                restart_required=True,
            )
        )

    types = {str(e["type"]).lower() for e in channels}
    accounts = {(str(e["type"]).lower(), e["name"]) for e in channels}
    no_channel = [
        b
        for b in bindings
        if match_of(b)["channel"] not in types
        or (
            match_of(b).get("account") is not None
            and (match_of(b)["channel"], match_of(b)["account"]) not in accounts
        )
    ]
    if no_channel:
        findings.append(
            HealthFinding(
                id="agents.binding.unknown_channel",
                severity="warn",
                surface="agents",
                title="A binding matches no configured channel",
                detail=(
                    "No [[channels.channels]] entry has the type (and name, when the binding "
                    "sets account) these bindings match, so they never route anything: "
                    + "; ".join(b["description"] for b in no_channel)
                    + ". Check the spelling with agentos channels list."
                ),
                evidence={"bindings": [b["summary"] for b in no_channel]},
                fix_steps=[
                    FixStep(label="List channel entries", command="agentos channels list"),
                    *(_remove_binding_step(b) for b in no_channel),
                ],
                restart_required=True,
            )
        )

    if shadowed:
        findings.append(
            HealthFinding(
                id="agents.binding.shadowed",
                severity="info",
                surface="agents",
                title="A binding can never match",
                detail=(
                    "An earlier rule of the same tier already matches everything these "
                    "match, so they are never used: "
                    + "; ".join(
                        f"#{index} ({bindings[index]['description']}) by #{winner}"
                        for index, winner in shadowed
                    )
                    + ". Remove them, or narrow the earlier rule."
                ),
                evidence={
                    "shadowed": [
                        {"binding": bindings[index]["summary"], "shadowedBy": winner}
                        for index, winner in shadowed
                    ]
                },
                # By index, highest first, so removing one does not renumber
                # the next; a rule identical to its winner is removed alone.
                fix_steps=[
                    FixStep(
                        label=f"Remove binding #{index}",
                        command=_unbind_command(bindings[index], by_index=True),
                    )
                    for index, _ in sorted(shadowed, reverse=True)
                ],
                restart_required=True,
            )
        )

    if any(a.get("enabled", True) for a in agents):
        defaulted = [
            e
            for e in channels
            if e.get("enabled", True)
            and e["agentId"] == "main"
            and not any(
                match_of(b)["channel"] == str(e["type"]).lower()
                and match_of(b).get("account") in (None, e["name"])
                for b in bindings
            )
        ]
        if defaulted:
            first = defaulted[0]
            candidates = sorted(str(a["id"]) for a in agents if a.get("enabled", True))
            findings.append(
                HealthFinding(
                    id="agents.channel.unbound_default",
                    severity="info",
                    surface="agents",
                    title="Channels still answer as main",
                    detail=(
                        "Several agents are configured, but no binding covers "
                        + ", ".join(e["name"] for e in defaulted)
                        + ", so every message there goes to main. That is fine if intended; "
                        "otherwise bind the channel (or a group in it) to an agent."
                    ),
                    evidence={"channels": [e["name"] for e in defaulted]},
                    fix_steps=[
                        FixStep(
                            label=f"Bind {first['name']} to {agent_id}",
                            command=(
                                f"agentos agents bind --agent {_command_arg(agent_id)} "
                                f"--channel {_command_arg(str(first['type']))} "
                                f"--account {_command_arg(first['name'])}"
                            ),
                            detail=(
                                "Only if every chat there belongs to this agent; add "
                                "--peer-kind/--peer to bind one chat."
                            ),
                        )
                        for agent_id in candidates
                    ],
                    restart_required=True,
                )
            )

    if pending:
        findings.append(
            HealthFinding(
                id="agents.binding.restart_pending",
                severity="info",
                surface="agents",
                title="Binding changes wait for a restart",
                detail=(
                    "The [[bindings]] in config differ from the ones the running gateway "
                    "routes with, which it read at startup. The findings above describe the "
                    "config; restart the gateway to route by it."
                ),
                evidence={"configured": len(bindings)},
                fix_steps=[FixStep(label="Restart the gateway", command="agentos gateway restart")],
                restart_required=True,
            )
        )
    return findings


def evaluate_channels(payload: dict[str, Any]) -> list[HealthFinding]:
    if "channels" not in payload:
        return _diagnostic_incomplete(
            "channels",
            expected_key="channels",
            inspect_command="agentos channels status --json",
        )

    raw_rows = payload.get("channels")
    if not isinstance(raw_rows, list):
        return _diagnostic_incomplete(
            "channels",
            expected_key="channels",
            inspect_command="agentos channels status --json",
        )
    if any(not isinstance(row, dict) for row in raw_rows):
        return _diagnostic_incomplete(
            "channels",
            expected_key="channel rows",
            inspect_command="agentos channels status --json",
        )

    findings: list[HealthFinding] = []
    rows = raw_rows
    if not rows:
        return [
            HealthFinding(
                id="channels.none_configured",
                severity="info",
                surface="channels",
                title="No channels are configured",
                detail=(
                    "No channel entrypoints are configured. AgentOS can run locally, "
                    "but external chat surfaces are unavailable."
                ),
                evidence={"channelCount": 0},
                fix_steps=[
                    FixStep(
                        label="Configure channels",
                        command="agentos configure --section channels",
                    )
                ],
            )
        ]

    for row in rows:
        name = str(row.get("name") or "unnamed")
        name_arg = _command_arg(name)
        status = str(row.get("status") or "unknown")
        if row.get("enabled") is False:
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.disabled",
                    severity="info",
                    surface="channels",
                    title=f"Channel {name} is disabled",
                    detail="The channel is configured but disabled on disk.",
                    evidence={"name": name, "status": status, "type": row.get("type")},
                    fix_steps=[
                        FixStep(
                            label="Enable channel",
                            command=f"agentos channels enable {name_arg}",
                        ),
                        FixStep(label="Restart gateway", command="agentos gateway restart"),
                    ],
                    restart_required=True,
                )
            )
        elif row.get("terminal_reason") or row.get("state") in {"terminal", "blocked"}:
            reason = str(row.get("terminal_reason") or row.get("state"))
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.terminal",
                    severity="error",
                    readiness_impact="degrades",
                    surface="channels",
                    title=f"Channel {name} needs your action",
                    detail=(
                        f"The channel stopped on a failure a restart cannot fix ({reason}). "
                        "The gateway health sweep does not restart it automatically; fix the "
                        "credentials or account, then restart the channel."
                    ),
                    evidence={
                        "name": name,
                        "status": status,
                        "state": row.get("state"),
                        "terminalReason": row.get("terminal_reason"),
                        "type": row.get("type"),
                    },
                    fix_steps=[
                        FixStep(
                            label="Update channel credentials",
                            command=f"agentos channels edit {name_arg} --token YOUR_TOKEN",
                            detail="Replace YOUR_TOKEN with a valid credential for the channel.",
                        ),
                        FixStep(
                            label="Restart channel",
                            command=f"agentos channels restart {name_arg} --yes",
                        ),
                    ],
                )
            )
        elif status in {"dead", "exhausted"}:
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.{status}",
                    severity="error",
                    readiness_impact="degrades",
                    surface="channels",
                    title=f"Channel {name} is {status}",
                    detail="The configured channel is not able to receive or send messages.",
                    evidence={"name": name, "status": status, "type": row.get("type")},
                    fix_steps=[
                        FixStep(
                            label="Restart channel",
                            command=f"agentos channels restart {name_arg} --yes",
                        ),
                        FixStep(
                            label="Inspect channels",
                            command=f"agentos channels status {name_arg} --json",
                        ),
                    ],
                )
            )
        elif status == "stopped":
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.stopped",
                    severity="warn",
                    surface="channels",
                    title=f"Channel {name} is stopped",
                    detail="The channel is configured and enabled but is not connected.",
                    evidence={"name": name, "status": status, "type": row.get("type")},
                    fix_steps=[
                        FixStep(
                            label="Inspect channels",
                            command=f"agentos channels status {name_arg} --json",
                        ),
                        FixStep(
                            label="Restart channel",
                            command=f"agentos channels restart {name_arg} --yes",
                        ),
                    ],
                )
            )
        elif status == "restarting":
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.restarting",
                    severity="warn",
                    surface="channels",
                    title=f"Channel {name} is restarting",
                    detail="The channel is recovering after dispatch errors.",
                    evidence={"name": name, "status": status, "type": row.get("type")},
                    fix_steps=[
                        FixStep(
                            label="Inspect channels",
                            command=f"agentos channels status {name_arg} --json",
                        )
                    ],
                )
            )
        elif status not in {"connected", "running", "ready", "healthy"}:
            findings.append(
                HealthFinding(
                    id=f"channel.{name}.unknown_status",
                    severity="warn",
                    surface="channels",
                    title=f"Channel {name} status needs review",
                    detail=(
                        f"The channel reported status {status}, which is not recognized "
                        "as a ready state."
                    ),
                    evidence={"name": name, "status": status, "type": row.get("type")},
                    fix_steps=[
                        FixStep(
                            label="Inspect channels",
                            command=f"agentos channels status {name_arg} --json",
                        ),
                        FixStep(
                            label="Restart channel",
                            command=f"agentos channels restart {name_arg} --yes",
                        ),
                    ],
                )
            )
    findings.extend(channel_admission_findings(rows))
    if findings:
        return findings
    status_counts: dict[str, int] = {}
    types: set[str] = set()
    enabled_count = 0
    for row in rows:
        status = str(row.get("status") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
        types.add(str(row.get("type") or "unknown"))
        if row.get("enabled") is not False:
            enabled_count += 1
    return [
        HealthFinding(
            id="channels.ready",
            severity="ok",
            surface="channels",
            title="Channels ready",
            detail=f"{len(rows)} configured channel entrypoints require no attention.",
            evidence={
                "channelCount": len(rows),
                "enabledCount": enabled_count,
                "statuses": status_counts,
                "types": sorted(types),
            },
        )
    ]


def evaluate_sandbox(payload: dict[str, Any]) -> list[HealthFinding]:
    posture = str(payload.get("posture") or "unknown")
    evidence = {
        key: value
        for key, value in payload.items()
        if key not in {"restart_required", "restartRequired"}
    }
    if posture == "unknown":
        return [
            HealthFinding(
                id="sandbox.posture.unknown",
                severity="warn",
                surface="sandbox",
                title="Sandbox posture is unknown",
                detail="AgentOS could not determine the current sandbox posture.",
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Inspect sandbox",
                        command="agentos sandbox status --json",
                    )
                ],
            )
        ]
    if posture == "bypass":
        return [
            HealthFinding(
                id="sandbox.posture.bypass",
                severity="info",
                surface="sandbox",
                title="Sandbox posture is bypass",
                detail="AgentOS is configured for maximum convenience, not strict isolation.",
                evidence=evidence,
                fix_steps=[
                    FixStep(label="Enable sandbox", command="agentos sandbox on"),
                    FixStep(label="Enable full posture", command="agentos sandbox full"),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    if posture == "custom":
        return [
            HealthFinding(
                id="sandbox.posture.custom",
                severity="warn",
                surface="sandbox",
                title="Sandbox posture is custom",
                detail="Sandbox and permission settings do not match a standard posture.",
                evidence=evidence,
                fix_steps=[
                    FixStep(
                        label="Inspect sandbox",
                        command="agentos sandbox status --json",
                    ),
                    FixStep(label="Enable sandbox", command="agentos sandbox on"),
                    FixStep(label="Restart gateway", command="agentos gateway restart"),
                ],
                restart_required=True,
            )
        ]
    return [
        HealthFinding(
            id="sandbox.posture.ready",
            severity="ok",
            surface="sandbox",
            title="Sandbox posture configured",
            detail=f"Sandbox posture is {posture}.",
            evidence=evidence,
        )
    ]


def evaluate_control_ui(payload: dict[str, Any]) -> list[HealthFinding]:
    """Warn when the bundled Control UI predates the frontend sources.

    ``payload["stale"]`` is ``None`` for wheel installs, a disabled Control UI,
    or a missing bundle — nothing to compare, so the doctor stays clean.

    ``optional`` rather than the ``degrades`` a warn defaults to: source mtimes
    are a hint, and ``git checkout`` / ``git pull`` rewrite them, so this can
    flag a legitimately fresh bundle. A heuristic that noisy must not turn the
    whole report yellow — the finding stays visible with its rebuild step while
    overall status stays ``ready``.
    """
    if not payload.get("stale"):
        return []
    return [
        HealthFinding(
            id="control_ui.stale",
            severity="warn",
            surface="control_ui",
            title="Bundled control UI is out of date",
            detail=(
                "The packaged React console predates the frontend sources "
                "in this checkout. Rebuild it so the web UI matches the "
                "current source tree. Switching branches also rewrites source "
                "timestamps, so a freshly built bundle can be flagged."
            ),
            readiness_impact="optional",
            evidence={key: value for key, value in payload.items() if key != "stale"},
            fix_steps=[
                FixStep(
                    label="Rebuild the Control UI bundle",
                    command=BUILD_CMD,
                    detail="Restart the gateway to clear the boot-time warning too.",
                )
            ],
        )
    ]
