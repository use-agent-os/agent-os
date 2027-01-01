"""API keys for the OpenAI-compatible endpoints (``[[gateway.http.api_keys]]``).

A client that only talks to ``/v1`` gets a key of its own, so its config never
holds the gateway token. The gateway keeps a SHA-256 of each key: a key is 256
random bits, so a slow hash would add nothing. A key is good for the two
endpoints in :data:`API_KEY_PATHS` and nothing else, in token mode only. Its
``agents`` list, when set, limits which agents it reaches there, its
``rate_limit_per_minute`` how many completions it may ask for, and its
``own_sessions`` which sessions it may continue.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from starlette.requests import Request

    from agentos.gateway.config import GatewayApiKeyConfig, GatewayConfig

#: Stamped on every key, so ``agentos.redact`` can tell one in a log or a transcript.
API_KEY_PREFIX = "aosk_"
#: The only paths a key opens, compared whole.
API_KEY_PATHS = frozenset({"/v1/models", "/v1/chat/completions"})

#: An agent id as ``model`` (``agentos/<agent_id>``) and a key's ``agents`` spell it.
AGENT_ID_RE = re.compile(r"[a-z0-9_-]{1,64}")
KEY_HASH_RE = re.compile(r"sha256:[0-9a-f]{64}")
_HIDDEN = "[hidden]"


def hash_api_key(key: str) -> str:
    return "sha256:" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_api_key() -> tuple[str, str]:
    """A new key and the hash to put in the config."""
    key = API_KEY_PREFIX + secrets.token_urlsafe(32)
    return key, hash_api_key(key)


def admitted_api_key(
    config: GatewayConfig, request: Request, token: str | None
) -> GatewayApiKeyConfig | None:
    """The configured key *token* is, or ``None`` when *request* may not use one.

    The path is the one the router matches (``scope["path"]``), not
    ``request.url``, which is built from the client's ``Host`` header. Every
    hash is compared, so the time taken does not say which one matched. The
    config is read live: a key removed by a reload stops working at once.
    """
    http = config.gateway.http
    if config.auth.mode != "token" or not http.chat_completions or not token:
        return None
    if request.scope.get("path") not in API_KEY_PATHS:
        return None
    presented = hash_api_key(token).encode("ascii")
    matched: GatewayApiKeyConfig | None = None
    for entry in http.api_keys:
        if hmac.compare_digest(presented, entry.key_hash.encode("ascii")):
            matched = entry
    return matched


def api_key_admits(config: GatewayConfig, request: Request, token: str | None) -> bool:
    """Whether *token* is one of the configured keys and *request* may use one."""
    return admitted_api_key(config, request, token) is not None


def hide_misplaced_keys(value: Any) -> Any:
    """*value* (raw ``api_keys``) with anything that may be a key itself masked.

    A validation error quotes its input, and a key pasted where its hash
    belongs must not reach a log that way. The masked value still fails.
    """

    def plain_ids(field: Any) -> bool:
        return isinstance(field, (list, tuple)) and all(
            isinstance(agent, str) and API_KEY_PREFIX not in agent for agent in field
        )

    def item(entry: Any) -> Any:
        if not isinstance(entry, dict):
            return _HIDDEN if isinstance(entry, str) else entry
        shown = {}
        for name, field in entry.items():
            text = field if isinstance(field, str) else ""
            safe = (
                (name == "name" and API_KEY_PREFIX not in text)
                or (name == "key_hash" and KEY_HASH_RE.fullmatch(text))
                or (name == "agents" and (field is None or plain_ids(field)))
                or (name == "rate_limit_per_minute" and isinstance(field, (int, type(None))))
                or (name == "own_sessions" and isinstance(field, (bool, type(None))))
            )
            shown[name] = field if safe else _HIDDEN
        return shown

    if isinstance(value, (list, tuple)):
        return [item(entry) for entry in value]
    return _HIDDEN


__all__ = [
    "AGENT_ID_RE",
    "API_KEY_PATHS",
    "API_KEY_PREFIX",
    "admitted_api_key",
    "api_key_admits",
    "hash_api_key",
    "hide_misplaced_keys",
    "new_api_key",
]
