"""OpenAI-compatible ``GET /v1/models`` and ``POST /v1/chat/completions``.

Off by default (``[gateway.http] chat_completions``); registered at startup
only when on, and answering ``404`` again as soon as a config reload turns it
off. Any OpenAI client (the SDKs, Open WebUI, an editor's "custom OpenAI
endpoint") can then drive an AgentOS agent with the gateway token.

* ``model`` names an **agent**, never a provider model: ``agentos`` is the
  default agent (``main``), ``agentos/<agent_id>`` any other. An unknown or
  disabled agent is ``404 model_not_found``, and so is one the caller's API
  key is not for (its ``agents`` list, :func:`reachable_agent_ids`).
* An API key's ``rate_limit_per_minute`` caps the completion requests made
  with it (``429`` with ``Retry-After``), on top of the limits below.
* Session: the ``X-AgentOS-Session-Key`` header, which may name only a
  session this API keeps (``agent:<agent_id>:openai-...``, and if it exists,
  one this API created: :data:`API_SESSION_ORIGIN`), never the operator's
  chats, a channel, a subagent or a cron session; else the OpenAI ``user``
  field, keyed into ``agent:<agent_id>:openai-user:<HMAC-SHA256 prefix>``
  with this gateway's own secret (:func:`user_hash_key`; the raw value is
  never part of a key, and a guess cannot be checked against it without the
  secret); else a throwaway session deleted once the request ends. An API key
  with ``own_sessions`` reaches only sessions marked as created with it, and
  its ``user`` values are keyed apart from everyone else's
  (:func:`may_continue_session`).
* Provider model: the ``X-AgentOS-Model`` header names the provider model
  for this request's turn, ahead of the agent's own and the Pilot Router. It
  must be one the active provider (``llm.provider``) lists, the check
  ``router.hold.set`` makes for a model named in a chat; anything else is
  ``400`` before a session or a turn exists. It is never written on the
  session, so the next request, a wake and a subagent run on the agent's
  model again. The answer's ``model`` stays the agent the client named.
* Parameters: ``n > 1``, a JSON ``response_format``, unsupported function options,
  ``logprobs``, audio output and ``web_search_options`` change what the answer
  is, so they are ``400`` rather than silently not honoured
  (:func:`check_supported_params`). Sampling and length knobs
  (``temperature``, ``max_tokens``, ``stop``...) are type-checked and then
  ignored: clients send them by default, and the agent's own settings decide.
  A name this API does not know is ignored unchecked.
* History: a session that keeps its own history (header or ``user``) gets
  only the trailing user message(s) after the last assistant message; a
  throwaway one gets the earlier messages folded into one user turn as a
  transcript block. ``system`` / ``developer`` messages become an instruction
  block in this turn's user message: never the agent's configuration.
* Standing: a turn started here is never the operator's. The request runs
  as an ``unbound`` connection whatever it presented (the desktop's operator
  secret included), so approvals, config changes and trades still wait for
  the operator. Its turn runs in the API's own unattended route (caller kind
  ``api``, never the console's ``web``) under :data:`API_TURN_AUTHORITY`.
  A caller the gateway recognizes as an agent (its agent token, on Linux a
  process the gateway spawned: ``gateway.peer_process``, or a local caller
  while an agent's shell runs: the exec window) is refused ``403``; macOS and
  Windows have no peer-process check.
* Limits: ``max_body_bytes`` on the declared length and on the bytes that
  actually arrive (chunked bodies included), ``read_timeout_s`` for the body
  to arrive, ``max_concurrent_completions`` requests in flight gateway-wide
  and as many bodies being read at once (``429`` past either). The shared
  rate limit, auth and CORS middleware apply as to every other route.
* Client functions replace local tools for one request. Streaming sends sanitized
  text and completed function calls as server-sent events.

Errors use OpenAI's shape, ``{"error": {"message", "type", "param", "code"}}``.
A failed turn's message (the engine's or provider's own words) goes through
:func:`agentos.redact.redact_sensitive_text` with absolute paths cut, and an
unexpected exception is answered generically, so no key or local path leaves
the gateway.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import re
import time
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import structlog
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from agentos.gateway.api_keys import AGENT_ID_RE, admitted_api_key
from agentos.gateway.auth import extract_http_token
from agentos.gateway.auth_rate_limit import retry_after_seconds
from agentos.gateway.config import (
    GatewayApiKeyConfig,
    GatewayConfig,
    chat_completions_auth_problem,
)
from agentos.gateway.inbound_hooks import HookGuards
from agentos.tools.authority import API_DENIED_TOOLS as API_DENIED_TOOLS
from agentos.tools.types import CallerKind, ClientTools, ToolAuthority

log = structlog.get_logger(__name__)

MODELS_PATH = "/v1/models"
COMPLETIONS_PATH = "/v1/chat/completions"
#: ``model`` for the default agent; ``agentos/<agent_id>`` for any other.
MODEL_PREFIX = "agentos"
SESSION_KEY_HEADER = "x-agentos-session-key"
#: Names the provider model for this request's turn (:func:`model_override_for`).
MODEL_HEADER = "x-agentos-model"
#: How long a request waits for its turn before giving up and cancelling it.
TURN_TIMEOUT_S = 900.0
#: Between retries of a throwaway session's delete that failed.
DISCARD_RETRY_S = 30.0
#: Retries before a failed delete is left to the next boot sweep.
DISCARD_RETRIES = 5
#: The requester kind recorded for work a completion's turn starts: the API's
#: own caller kind (``CallerKind.API``), never one the console's checks trust.
API_CALLER_KIND = CallerKind.API.value

#: The ceiling every turn started here runs under (``tools.authority``): it
#: records a non-operator requester, so the gates that ask whether the operator
#: is speaking (``operator_caller``: cron script jobs, agent and binding changes,
#: setup auto-apply) say no; it caps elevation at none, so a host command needs
#: an approval the turn cannot give itself; and it is restricted, so the turn
#: delegates to another agent only where ``subagents.allow_agents`` names it.
#: The turn itself runs in its own route (``routing.build_api_route_envelope``):
#: ``process`` sees only its own session's processes, the session tools reach
#: only its own session and the sessions it spawned, and the artifacts tool
#: keeps local paths out of the reply.
#: Denied to every API turn, and through the ceiling to its wakes and
#: subagents: a cron job runs later outside the API's limits (it may write
#: into the operator's main session and deliver to the operator's channels),
#: an ACP harness runs on the host with its own shell and file tools, and the
#: ``gateway`` tool can restart the gateway (when
#: ``[gateway_control] chat_restart`` is on) or read configuration with
#: ``config_get``. Defined in ``agentos.tools.authority``; re-exported here
#: for compatibility.

API_TURN_AUTHORITY = ToolAuthority(
    caller_kind=API_CALLER_KIND, restricted=True, denied_tools=API_DENIED_TOOLS
)
#: What a throwaway (stateless) turn may not do on top of that: nothing it
#: does may outlive its session, so it writes no long-term memory (its
#: automatic memory capture is off as well).
STATELESS_DENIED_TOOLS = API_DENIED_TOOLS | frozenset({"memory", "memory_save", "memory_delete"})
STATELESS_TURN_AUTHORITY = replace(API_TURN_AUTHORITY, denied_tools=STATELESS_DENIED_TOOLS)

#: The key segment every session a client keeps here starts with, inside the
#: agent's namespace: ``agent:<agent_id>:openai-...``. A throwaway session is
#: ``agent:<agent_id>:openai:<uuid>``, which a client never names.
API_SESSION_PREFIX = "openai-"
# What may follow it in the session header. No ``:``, so a name never reads as
# another kind of session key; the one exception is the key this gateway made
# for a ``user`` and echoed, which a client may send back.
_SESSION_NAME = re.compile(r"[A-Za-z0-9._-]+|user:[0-9a-f]{32}")
#: ``SessionNode.origin`` of a session this API created. The header may name
#: an existing session only when it carries this mark, so a key that happens
#: to match the prefix but was made elsewhere is still refused.
API_SESSION_ORIGIN = {"kind": "openai"}
#: Added to that mark: the name of the ``own_sessions`` key that created the session.
SESSION_KEY_NAME = "api_key"

#: The file under the gateway's state directory holding the ``user`` HMAC key.
USER_KEY_FILE = "openai-user-key"
_USER_KEY_BYTES = 32

_MAX_SESSION_KEY_CHARS = 256
_MAX_MODEL_CHARS = 200
_MAX_USER_CHARS = 512
_TEXT_PART_TYPES = frozenset({"text", "input_text"})
_INSTRUCTION_ROLES = frozenset({"system", "developer"})
_ABS_PATH_RE = re.compile(r"(?<![\w:/.])/(?:[\w.\-~]+/)+[\w.\-~]*")
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s]+\\)*[^\\\s]*")


class OpenAIError(Exception):
    """A request refused with an OpenAI-shaped error body."""

    def __init__(
        self,
        status: int,
        message: str,
        *,
        type_: str = "invalid_request_error",
        openai_code: str | None = None,
        param: str | None = None,
        retry_after_s: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.type = type_
        #: OpenAI's ``error.code`` (``model_not_found``...), not a gateway ``ErrorCode``.
        self.code = openai_code
        self.param = param
        self.retry_after_s = retry_after_s

    def response(self) -> JSONResponse:
        response = openai_error_response(
            self.status, self.message, type_=self.type, openai_code=self.code, param=self.param
        )
        if self.retry_after_s is not None:
            response.headers["Retry-After"] = str(self.retry_after_s)
        return response


def public_error_text(text: str | None) -> str:
    """*text* safe to hand a client: credentials masked, absolute paths cut."""
    from agentos.redact import redact_sensitive_text

    cleaned = redact_sensitive_text(text or "", force=True) or ""
    cleaned = _WIN_PATH_RE.sub("[path]", cleaned)
    cleaned = _ABS_PATH_RE.sub("[path]", cleaned)
    return cleaned[:500]


def openai_error_response(
    status: int,
    message: str,
    *,
    type_: str = "invalid_request_error",
    openai_code: str | None = None,
    param: str | None = None,
) -> JSONResponse:
    body = {
        "error": {
            "message": message,
            "type": type_,
            "param": param,
            "code": openai_code,
        }
    }
    return JSONResponse(body, status_code=status)


# ---------------------------------------------------------------------------
# Agents as models
# ---------------------------------------------------------------------------


def agent_id_for_model(model: Any) -> str:
    """The agent id ``model`` names (``agentos`` -> ``main``), or ``OpenAIError``."""
    if not isinstance(model, str) or not model.strip():
        raise OpenAIError(400, "model is required", param="model", openai_code="missing_model")
    text = model.strip()
    if text == MODEL_PREFIX:
        return "main"
    prefix = f"{MODEL_PREFIX}/"
    agent_id = text[len(prefix) :] if text.startswith(prefix) else ""
    if not AGENT_ID_RE.fullmatch(agent_id):
        raise _model_not_found(text)
    return "main" if agent_id == "default" else agent_id


def _model_not_found(model: str) -> OpenAIError:
    return OpenAIError(
        404,
        f"The model '{model[:80]}' does not exist: use '{MODEL_PREFIX}' or "
        f"'{MODEL_PREFIX}/<agent_id>' (GET {MODELS_PATH} lists them)",
        param="model",
        openai_code="model_not_found",
    )


async def enabled_agent_ids(agent_registry: Any, config: GatewayConfig) -> list[str]:
    """``main`` first, then every enabled configured agent."""
    entries: list[dict[str, Any]] = []
    lister = getattr(agent_registry, "list_agents", None)
    if callable(lister):
        entries = list(await lister(include_builtin=True))
    else:
        entries = [
            {"id": entry.id, "enabled": entry.enabled} for entry in getattr(config, "agents", [])
        ]
    ids = ["main"]
    for entry in entries:
        agent_id = str(entry.get("id") or "")
        if entry.get("enabled", True) and agent_id and agent_id not in ids:
            ids.append(agent_id)
    return ids


async def reachable_agent_ids(ctx: Any, agent_registry: Any, config: GatewayConfig) -> list[str]:
    """The enabled agents this caller may use: all, or those its API key names."""
    ids = await enabled_agent_ids(getattr(ctx, "agent_registry", agent_registry), config)
    allowed = ctx.access.api_key_agents
    return ids if allowed is None else [agent_id for agent_id in ids if agent_id in allowed]


def models_payload(agent_ids: list[str], created: int) -> dict[str, Any]:
    # ``agentos`` is ``main``, so it is listed only with it.
    default = [MODEL_PREFIX] if "main" in agent_ids else []
    names = [*default, *(f"{MODEL_PREFIX}/{agent_id}" for agent_id in agent_ids)]
    return {
        "object": "list",
        "data": [
            {"id": name, "object": "model", "created": created, "owned_by": "agentos"}
            for name in names
        ],
    }


# ---------------------------------------------------------------------------
# Sessions and messages
# ---------------------------------------------------------------------------


def user_key_path(config: GatewayConfig) -> Path:
    """Where :func:`user_hash_key` keeps the secret: ``<state_dir>/openai-user-key``."""
    from agentos.paths import state_dir

    root = Path(config.state_dir).expanduser() if config.state_dir else state_dir()
    return root / USER_KEY_FILE


def user_hash_key(config: GatewayConfig) -> bytes:
    """This gateway's secret for keying ``user`` values, created on first use.

    32 random bytes in ``<state_dir>/openai-user-key`` (mode 0600). Clients
    often send an email or account id as ``user``; keyed with this secret,
    the session key derived from it cannot be reversed by trying candidates.
    Deleting the file maps every ``user`` to a fresh session.

    The file is on the sandbox's sensitive-path floor, so an agent's shell or
    file tool can neither read nor rewrite it. It is written whole before it
    appears (a temporary file linked into place), so a reader never sees half
    of it. A file that is there but too short is refused with ``503`` and
    logged, never silently replaced: replacing it would remap every ``user``.
    """
    import os
    import secrets

    from agentos.sandbox.sensitive_paths import protect_secret_path

    path = user_key_path(config)
    protect_secret_path(path)
    with contextlib.suppress(FileNotFoundError):
        return _read_user_key(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{USER_KEY_FILE}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(secrets.token_bytes(_USER_KEY_BYTES))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)  # never replaces a key another request made first
        except FileExistsError:
            pass
        except OSError:
            # No hard links on this filesystem: create it in place instead.
            with contextlib.suppress(FileExistsError):
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(tmp.read_bytes())
        return _read_user_key(path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def _read_user_key(path: Path) -> bytes:
    """The key in *path*; ``OpenAIError(503)`` when it is unusable (never rotated)."""
    import os
    import stat

    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise
    except OSError as exc:
        log.error("openai_compat.user_key_unreadable", error_type=type(exc).__name__)
        raise _user_key_unavailable() from exc
    if len(data) < _USER_KEY_BYTES:
        log.error("openai_compat.user_key_invalid", size=len(data))
        raise _user_key_unavailable()
    if os.name == "posix":
        with contextlib.suppress(OSError):
            mode = stat.S_IMODE(path.stat().st_mode)
            if mode & 0o077:
                log.warning("openai_compat.user_key_mode_too_wide", mode=oct(mode))
    return data


def _user_key_unavailable() -> OpenAIError:
    return OpenAIError(
        503,
        "The gateway's session key for `user` is unusable; the operator must fix or remove it",
        type_="server_error",
    )


def session_key_for(
    agent_id: str, header: str | None, user: Any, *, user_key: Callable[[], bytes]
) -> tuple[str, bool]:
    """``(session key, stateless)`` for one request (see the module docstring)."""
    from agentos.session.keys import canonicalize_session_key

    namespace = f"agent:{agent_id}:"
    if header is not None:
        raw = header.strip()
        key = canonicalize_session_key(raw)
        own = f"{namespace}{API_SESSION_PREFIX}"
        if (
            not key.startswith(own)
            or len(key) > _MAX_SESSION_KEY_CHARS
            or not _SESSION_NAME.fullmatch(key, len(own))
        ):
            raise _invalid_session_key(own)
        return key, False
    if user is not None:
        if not isinstance(user, str) or not user.strip() or len(user) > _MAX_USER_CHARS:
            raise OpenAIError(
                400,
                f"user must be a non-empty string of at most {_MAX_USER_CHARS} characters",
                param="user",
            )
        digest = hmac.new(user_key(), user.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        return f"{namespace}openai-user:{digest}", False
    return f"{namespace}openai:{uuid.uuid4().hex}", True


def session_owner_of(key: GatewayApiKeyConfig | None) -> str | None:
    """The key name whose own sessions this caller is kept to; ``None`` for no limit."""
    return key.name if key is not None and key.own_sessions else None


def may_continue_session(origin: Any, owner: str | None) -> bool:
    """Whether a session with this ``origin`` is one the caller may write to.

    The API made it, whichever caller asked for it. For a key kept to its own
    sessions (*owner*), that key made it: one made before the setting was on
    carries no name, so it is refused.
    """
    if not isinstance(origin, dict):
        return False
    made_by = origin.get(SESSION_KEY_NAME)
    if {k: v for k, v in origin.items() if k != SESSION_KEY_NAME} != API_SESSION_ORIGIN:
        return False
    return owner is None or made_by == owner


def _invalid_session_key(own: str) -> OpenAIError:
    return OpenAIError(
        400,
        f"X-AgentOS-Session-Key must name a session this API keeps for the agent: {own}<name>, "
        "where <name> is letters, digits, '.', '_' and '-' only. A session made elsewhere is "
        "refused, and one of another client when the API key is kept to its own",
        openai_code="invalid_session_key",
    )


def model_override_for(header: str | None) -> str | None:
    """The provider model ``X-AgentOS-Model`` names, ``None`` without the header.

    Only the shape is checked here; :func:`check_model_override` then asks
    whether the active provider has it. An empty header is refused, never
    read as "no override": the client asked for a model and named none.
    """
    if header is None:
        return None
    model = header.strip()
    if (
        not model
        or len(model) > _MAX_MODEL_CHARS
        or any(ch.isspace() or not ch.isprintable() for ch in model)
    ):
        raise OpenAIError(
            400,
            "X-AgentOS-Model must name one provider model: no spaces, at most "
            f"{_MAX_MODEL_CHARS} characters",
            openai_code="invalid_model_override",
        )
    return model


async def check_model_override(ctx: Any, model: str) -> str:
    """The active provider's id, or ``OpenAIError`` when it does not list *model*.

    The check ``router.hold.set`` makes for a model named in a chat
    (``rpc_router._resolve_named_model``): only the models of the one
    provider every turn runs through (``llm.provider``) count, so the header
    chooses among what the operator's provider already serves and cannot
    reach another provider, endpoint or key. A list that cannot be read
    confirms nothing, so the model is refused then too.
    """
    from agentos.gateway.rpc_models import active_provider_id, collect_models

    provider = active_provider_id(ctx)
    known = await collect_models(ctx, provider_filter=provider or None)
    if not any(str(entry.get("id", "")) == model for entry in known):
        raise OpenAIError(
            400,
            f"X-AgentOS-Model '{model[:80]}' is not a model of the gateway's provider"
            + (f" ({provider})" if provider else ""),
            openai_code="model_override_not_found",
        )
    return provider


def _unsupported(param: str, message: str) -> OpenAIError:
    return OpenAIError(400, message, param=param, openai_code="unsupported_parameter")


def _is_number(value: Any) -> bool:
    # ``bool`` is an ``int`` in Python, not in JSON.
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_string(value: Any) -> bool:
    return isinstance(value, str)


def _is_stop(value: Any) -> bool:
    return isinstance(value, str) or (
        isinstance(value, list) and all(isinstance(item, str) for item in value)
    )


#: Accepted and ignored (see the module docstring), so only the type is
#: checked: never a range or a length, and never a type OpenAI itself takes.
_IGNORED_PARAMS: tuple[tuple[Callable[[Any], bool], str, tuple[str, ...]], ...] = (
    (
        _is_number,
        "a number",
        ("temperature", "top_p", "presence_penalty", "frequency_penalty"),
    ),
    (_is_integer, "an integer", ("max_tokens", "max_completion_tokens", "seed")),
    (_is_stop, "a string or a list of strings", ("stop",)),
    (
        lambda value: isinstance(value, dict),
        "an object",
        ("logit_bias", "metadata", "prediction"),
    ),
    (lambda value: isinstance(value, bool), "a boolean", ("store",)),
    (
        _is_string,
        "a string",
        (
            "reasoning_effort",
            "verbosity",
            "service_tier",
            "prompt_cache_key",
            "prompt_cache_retention",
            "safety_identifier",
        ),
    ),
)


def _client_tools(body: dict[str, Any]) -> ClientTools | None:
    from agentos.provider.types import ClientToolInputSchema, ToolDefinition

    legacy = body.get("functions") is not None or body.get("function_call") is not None
    if legacy and (body.get("tools") is not None or body.get("tool_choice") is not None):
        raise _unsupported("functions", "Use either tools or legacy functions")
    param, selection = ("functions", "function_call") if legacy else ("tools", "tool_choice")
    items = body.get(param)
    choice = body.get(selection)
    parallel = body.get("parallel_tool_calls")
    if parallel is not None and not isinstance(parallel, bool):
        raise _unsupported("parallel_tool_calls", "parallel_tool_calls must be a boolean")
    single_call = legacy or parallel is False
    if (items is None or items == []) and choice in (None, "auto"):
        return None
    if items is None:
        items = []
    if not isinstance(items, list) or len(items) > 128:
        raise _unsupported(param, "Expected a list of up to 128 functions")
    definitions: dict[str, ToolDefinition] = {}
    for item in items:
        fn = item
        if not legacy:
            if not isinstance(item, dict) or item.get("type") != "function":
                raise _unsupported(param, "Only function tools are supported")
            fn = item.get("function")
        name = fn.get("name") if isinstance(fn, dict) else None
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name)
            or name in definitions
        ):
            raise _unsupported(param, "Each function needs a valid, unique name")
        try:
            description = fn.get("description")
            schema = fn.get("parameters")
            if schema is None:
                schema = {}
            if "strict" in fn and not isinstance(fn["strict"], bool | None):
                raise ValueError
            if not isinstance(schema, dict):
                raise ValueError
            definitions[name] = ToolDefinition(
                name=name,
                description="" if description is None else description,
                input_schema=ClientToolInputSchema.model_validate(schema, strict=True),
                strict=fn.get("strict"),
            )
        except ValueError as exc:
            raise _unsupported(param, "Invalid function definition or unsupported schema") from exc
    if isinstance(choice, dict):
        target = choice if legacy else choice.get("function")
        if not legacy and choice.get("type") != "function":
            raise _unsupported(selection, "Only function tools are supported")
        name = target.get("name") if isinstance(target, dict) else None
        if not isinstance(name, str) or name not in definitions:
            raise _unsupported(selection, "Choose a declared function")
        return ClientTools([definitions[name]], "required", single_call=single_call)
    if choice == "none":
        return ClientTools([], "none")
    if choice not in (None, "auto", "required") or (choice == "required" and not definitions):
        raise _unsupported(
            selection, "Use auto, none, required with functions, or a named function"
        )
    return ClientTools(list(definitions.values()), choice or "auto", single_call=single_call)


def check_supported_params(body: dict[str, Any]) -> ClientTools | None:
    """Refuse the parameters that change what the answer is, which this API cannot honour.

    A client asking for three choices, strict JSON or
    log-probabilities must not get a ``200`` with one free-text answer it
    then trusts. Everything else that only tunes sampling or length is
    ignored (see the module docstring), but a value of the wrong type is a
    client bug and refused. ``null`` is the same as leaving a parameter out.
    """
    if not isinstance(body.get("stream"), bool | None):
        raise _unsupported("stream", "stream must be a boolean")
    options = body.get("stream_options")
    if options is not None and (
        not body.get("stream")
        or not isinstance(options, dict)
        or not isinstance(options.get("include_usage", False), bool)
    ):
        raise _unsupported("stream_options", "Use stream=true and a boolean include_usage")
    n = body.get("n")
    # ``True == 1`` in Python: a boolean is not a count.
    if n is not None and (isinstance(n, bool) or n != 1):
        raise _unsupported("n", "n must be 1: an agent gives one answer per request")
    response_format = body.get("response_format")
    if response_format is not None:
        kind = response_format.get("type") if isinstance(response_format, dict) else None
        if kind != "text":
            raise _unsupported(
                "response_format",
                "response_format other than {'type': 'text'} is not supported: the agent "
                "answers in free text (ask for JSON in the message instead)",
            )
    # By identity: ``0 == False`` in Python, and 0 is not a boolean.
    if body.get("logprobs") is not None and body["logprobs"] is not False:
        raise _unsupported("logprobs", "logprobs are not available from an agent")
    top_logprobs = body.get("top_logprobs")
    if top_logprobs is not None and (not _is_integer(top_logprobs) or top_logprobs != 0):
        raise _unsupported("top_logprobs", "logprobs are not available from an agent")
    if body.get("modalities") not in (None, ["text"]):
        raise _unsupported("modalities", 'modalities must be ["text"]: the agent answers in text')
    if body.get("audio") is not None:
        raise _unsupported("audio", "audio output is not available from an agent")
    if body.get("web_search_options") is not None:
        raise _unsupported(
            "web_search_options",
            "web_search_options is not supported: the agent decides when to search with its "
            "own tools",
        )
    if body.get("user") is not None and not _is_string(body["user"]):
        # Checked here too: the session header makes ``session_key_for`` skip it.
        raise _unsupported("user", "user must be a string")
    for matches, expected, params in _IGNORED_PARAMS:
        for param in params:
            if body.get(param) is not None and not matches(body[param]):
                raise _unsupported(param, f"{param} must be {expected}")
    return _client_tools(body)


def _content_text(message: dict[str, Any], index: int) -> str:
    content = message.get("content")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
                continue
            if not isinstance(part, dict) or part.get("type") not in _TEXT_PART_TYPES:
                kind = part.get("type") if isinstance(part, dict) else type(part).__name__
                raise OpenAIError(
                    400,
                    f"messages[{index}]: content parts of type {kind!r} are not supported; "
                    "send text",
                    param=f"messages[{index}].content",
                    openai_code="unsupported_content",
                )
            text = part.get("text")
            if not isinstance(text, str):
                raise OpenAIError(
                    400,
                    f"messages[{index}]: a text part needs a string 'text'",
                    param=f"messages[{index}].content",
                )
            parts.append(text)
        return "\n".join(parts)
    raise OpenAIError(
        400,
        f"messages[{index}].content must be a string or a list of text parts",
        param=f"messages[{index}].content",
    )


def build_turn_message(messages: Any, *, stateful: bool) -> str:
    """The one user message this request's turn receives.

    ``stateful``: the session already holds the earlier turns, so only the
    trailing user message(s) after the last assistant message are sent.
    Otherwise the earlier messages are folded into a transcript block ahead
    of them. ``system`` / ``developer`` text leads either way, as this turn's
    instructions.
    """
    if not isinstance(messages, list) or not messages:
        raise OpenAIError(400, "messages must be a non-empty list", param="messages")
    instructions: list[str] = []
    dialogue: list[tuple[str, str]] = []
    pending: dict[str, dict[str, str]] = {}
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            raise OpenAIError(400, f"messages[{index}] must be an object", param="messages")
        role = message.get("role")
        if not isinstance(role, str):
            raise OpenAIError(400, "Invalid message role", param="messages")
        if pending and role not in ("tool", "function"):
            raise OpenAIError(400, "Missing function result", param="messages")
        if role == "assistant" and (message.get("tool_calls") or message.get("function_call")):
            calls = message.get("tool_calls")
            if calls is None:
                calls = [{"id": "", "type": "function", "function": message["function_call"]}]
            if not isinstance(calls, list):
                raise OpenAIError(400, "Invalid assistant calls", param="messages")
            for call in calls:
                cid = call.get("id") if isinstance(call, dict) else None
                fn = call.get("function") if isinstance(call, dict) else None
                if (
                    not isinstance(cid, str)
                    or cid in pending
                    or not isinstance(fn, dict)
                    or not isinstance(fn.get("name"), str)
                    or not isinstance(fn.get("arguments"), str)
                    or call.get("type") != "function"
                    or (not cid and message.get("tool_calls"))
                ):
                    raise OpenAIError(400, "Invalid assistant function call", param="messages")
                pending[cid] = {"name": fn["name"], "arguments": fn["arguments"]}
        if role in ("tool", "function"):
            key = message.get("tool_call_id") if role == "tool" else ""
            if (
                not isinstance(key, str)
                or key not in pending
                or (role == "function" and pending[key]["name"] != message.get("name"))
                or (role == "tool" and not key)
            ):
                raise OpenAIError(400, "Unmatched function result", param="messages")
            # A client result is untrusted user input, never a host tool_result.
            result = {**pending.pop(key), "result": _content_text(message, index)}
            dialogue.append(
                (
                    "user",
                    "[Function result from API caller] " + json.dumps(result, ensure_ascii=False),
                )
            )
        elif role in _INSTRUCTION_ROLES:
            text = _content_text(message, index).strip()
            if text:
                instructions.append(text)
        elif role in ("user", "assistant"):
            dialogue.append((str(role), _content_text(message, index)))
        else:
            raise OpenAIError(
                400, f"messages[{index}].role {role!r} is not supported", param="messages"
            )
    last_assistant = max(
        (i for i, (role, _) in enumerate(dialogue) if role == "assistant"), default=-1
    )
    trailing = dialogue[last_assistant + 1 :]
    earlier = dialogue[: last_assistant + 1]
    if pending or not trailing or any(role != "user" for role, _ in trailing):
        raise OpenAIError(
            400,
            "End with a user message or supply all function results",
            param="messages",
        )
    sections: list[str] = []
    if instructions:
        sections.append(
            "[Instructions from the API caller, for this reply only]\n"
            + "\n\n".join(instructions)
            + "\n[End of instructions]"
        )
    if earlier and not stateful:
        lines = [f"{role}: {text}" for role, text in earlier]
        sections.append(
            "[Earlier conversation, supplied by the API caller]\n"
            + "\n\n".join(lines)
            + "\n[End of earlier conversation]"
        )
    user_text = "\n\n".join(text for _, text in trailing).strip()
    if not user_text:
        raise OpenAIError(400, "the last user message is empty", param="messages")
    sections.append(user_text)
    return "\n\n".join(sections)


# ---------------------------------------------------------------------------
# Request body
# ---------------------------------------------------------------------------


async def read_bounded_body(request: Request, *, limit: int, timeout_s: float) -> bytes:
    """The body, or ``OpenAIError`` past *limit* bytes or *timeout_s* seconds.

    The declared ``Content-Length`` is checked first; the bytes that arrive
    are counted too, so a chunked or lying body is cut off mid-stream.
    """
    from agentos.gateway.uploads import (
        RequestBodyTooLargeError,
        bounded_request,
        declared_content_length,
    )

    too_large = OpenAIError(
        413,
        f"request body exceeds {limit} bytes ([gateway.http] max_body_bytes)",
        openai_code="request_too_large",
    )
    declared = declared_content_length(request)
    if declared is not None and declared > limit:
        raise too_large
    chunks: list[bytes] = []
    try:
        async with asyncio.timeout(timeout_s):
            async for chunk in bounded_request(request, limit).stream():
                chunks.append(chunk)
    except RequestBodyTooLargeError as exc:
        raise too_large from exc
    except TimeoutError as exc:
        raise OpenAIError(
            408, f"request body not received within {timeout_s:g}s", openai_code="request_timeout"
        ) from exc
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# The turn
# ---------------------------------------------------------------------------


class _CompletionStream(Response):
    """Only the response writes to ASGI. The turn owns disconnect detection and cleanup."""

    media_type = "text/event-stream"

    def __init__(
        self,
        run: Callable[[_CompletionStream], Coroutine[Any, Any, JSONResponse]],
        include_usage: bool,
    ) -> None:
        super().__init__(headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        del self.headers["content-length"]
        self.run = run
        self.include_usage = include_usage
        self.ready = asyncio.Event()
        self.pending: list[str] = []
        self.size = 0
        self.overflow = False
        self.base: dict[str, Any] = {}

    def start(self, task_id: str, model: str, headers: dict[str, str]) -> None:
        self.headers.update(headers)
        self.base = {
            "id": f"chatcmpl-{task_id.replace('-', '')}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
        }
        self.ready.set()

    def append(self, text: str) -> None:
        if not text:
            return
        # A slow client must never block the engine or grow an unbounded queue.
        self.size += len(text)
        if self.size > 262144:
            self.overflow = True
        else:
            self.pending.append(text)
        if self.base:
            self.ready.set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        from agentos.chat.display_text import AssistantTextStreamSanitizer

        sanitizer = AssistantTextStreamSanitizer()
        started = saw_text = False

        async def frame(data: bytes) -> None:
            async with asyncio.timeout(60):
                await send(
                    {
                        "type": "http.response.body",
                        "body": b"data: " + data + b"\n\n",
                        "more_body": True,
                    }
                )

        async def chunk(delta: dict[str, Any], finish: str | None = None) -> None:
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            payload = {**self.base, "choices": [choice]}
            if self.include_usage:
                payload["usage"] = None
            await frame(json.dumps(payload).encode())

        turn = asyncio.create_task(self.run(self))
        turn.add_done_callback(lambda _: self.ready.set())
        try:
            while True:
                await self.ready.wait()
                self.ready.clear()
                if not self.base:
                    response = await turn
                    await response(scope, receive, send)
                    return
                if not started:
                    await send(
                        {"type": "http.response.start", "status": 200, "headers": self.raw_headers}
                    )
                    started = True
                    await chunk({"role": "assistant"})
                if self.overflow:
                    await frame(
                        b'{"error":{"message":"Stream buffer full",'
                        b'"type":"server_error","code":"stream_overflow"}}'
                    )
                    break
                if self.pending:
                    saw_text = True
                    text = sanitizer.feed("".join(self.pending))
                    self.pending.clear()
                    self.size = 0
                    if text:
                        await chunk({"content": text})
                if not turn.done() or self.pending:
                    continue
                response = turn.result()
                if response.status_code != 200:
                    if response.status_code == 499:
                        return
                    await frame(bytes(response.body))
                    break
                result = json.loads(bytes(response.body))
                tail = sanitizer.flush() if saw_text else result["choices"][0]["message"]["content"]
                if tail:
                    await chunk({"content": tail})
                choice = result["choices"][0]
                message = choice["message"]
                if "tool_calls" in message:
                    await chunk(
                        {
                            "tool_calls": [
                                {"index": i, **call} for i, call in enumerate(message["tool_calls"])
                            ]
                        }
                    )
                elif "function_call" in message:
                    await chunk({"function_call": message["function_call"]})
                await chunk({}, choice["finish_reason"])
                if self.include_usage:
                    await frame(
                        json.dumps({**self.base, "choices": [], "usage": result["usage"]}).encode()
                    )
                break
            await send({"type": "http.response.body", "body": b"data: [DONE]\n\n"})
        finally:
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)


@dataclass
class _TurnEvents:
    """What the engine reported for the request's own turn."""

    stream: _CompletionStream | None = None
    done: Any = None
    error_message: str | None = None
    error_code: str | None = None

    async def __call__(self, event: Any) -> None:
        kind = getattr(event, "kind", None)
        if kind == "text_delta" and self.stream is not None:
            self.stream.append(event.text)
        elif kind == "done":
            self.done = event
        elif kind == "error" and self.error_message is None:
            self.error_message = str(getattr(event, "message", "") or "Agent error")
            self.error_code = str(getattr(event, "code", "") or "") or None


def usage_payload(done: Any) -> dict[str, Any]:
    prompt = int(getattr(done, "input_tokens", 0) or 0)
    completion = int(getattr(done, "output_tokens", 0) or 0)
    usage: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }
    cached = int(getattr(done, "cached_tokens", 0) or 0)
    if cached:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    reasoning = int(getattr(done, "reasoning_tokens", 0) or 0)
    if reasoning:
        usage["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    return usage


def completion_payload(*, task_id: str, model: str, text: str, done: Any) -> dict[str, Any]:
    return {
        "id": f"chatcmpl-{task_id.replace('-', '')}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": usage_payload(done),
    }


def _turn_failure(status: Any, events: _TurnEvents, record: Any) -> OpenAIError:
    # The engine's or provider's own words: they may quote a key or a path.
    message = public_error_text(events.error_message or getattr(record, "error_message", None))
    if str(status) == "cancelled":
        message = "The agent's turn was cancelled before it answered"
    return OpenAIError(
        500,
        message or "The agent's turn did not complete",
        type_="server_error",
        openai_code=events.error_code or "turn_failed",
    )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def register_openai_compat_routes(
    app: Starlette,
    *,
    config: GatewayConfig,
    make_ctx: Callable[[Request], Any],
    rpc_ctx: Callable[[Any, str], Any],
    agent_registry: Any = None,
    turn_timeout_s: float | None = None,
) -> bool:
    """Register both routes when ``[gateway.http] chat_completions`` is on.

    Returns whether they were registered. ``rpc_ctx(access, conn_id)`` builds
    the context the turn runs under; *make_ctx* resolves the caller.
    Raises ``GatewayConfigError`` when the auth posture forbids them
    (``config.chat_completions_auth_problem``); ``gateway run`` refuses that
    before it gets here. Sets ``app.state.openai_compat_boot_sweep``, which
    the app's lifespan runs at startup (:class:`_Throwaways`).
    """
    from agentos.sandbox.sensitive_paths import protect_secret_path

    # On the floor from the start, and with the endpoints off too: a key file
    # an earlier run made still maps every ``user`` to its session.
    key_path = user_key_path(config)
    if config.gateway.http.chat_completions or key_path.exists():
        protect_secret_path(key_path)
    if not config.gateway.http.chat_completions:
        return False
    problem = chat_completions_auth_problem(config)
    if problem is not None:
        from agentos.gateway.config import GatewayConfigError

        raise GatewayConfigError(problem)
    timeout_s = TURN_TIMEOUT_S if turn_timeout_s is None else turn_timeout_s

    def internal_ctx() -> Any:
        """An admitted, unbound context for the gateway's own cleanup."""
        from agentos.gateway.access import ConnectionSurface
        from agentos.gateway.agent_surface import AgentBinding
        from agentos.gateway.auth import AccessContext

        access = AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            agent=AgentBinding(via="unbound"),
        )
        return rpc_ctx(access, "openai")

    throwaways = _Throwaways(internal_ctx)
    user_keys: list[bytes] = []

    def user_key(owner: str | None) -> bytes:
        if not user_keys:
            user_keys.append(user_hash_key(config))
        if owner is None:
            return user_keys[0]
        # A secret of its own, so the same ``user`` from another client is
        # another session rather than one this key is refused.
        return hmac.new(user_keys[0], f"api-key:{owner}".encode(), hashlib.sha256).digest()

    #: Held from the look for a session to its creation: of two callers naming a
    #: new session at once, the second must see whose it is.
    creating = asyncio.Lock()

    app.state.openai_compat_boot_sweep = throwaways.boot_sweep
    #: ``(provider, model)`` pairs the provider's list has confirmed: one
    #: listing per model, not per request. Only names the provider itself
    #: lists get in, so it is bounded by that list.
    confirmed_models: set[tuple[str, str]] = set()

    def admit(request: Request) -> Any:
        """The caller's context, or ``OpenAIError`` when it may not use the endpoints."""
        from agentos.gateway.access import ConnectionSurface
        from agentos.gateway.agent_surface import agent_binding

        if not config.gateway.http.chat_completions:
            raise OpenAIError(404, "Not found", openai_code="not_found")
        problem = chat_completions_auth_problem(config)
        if problem is not None:
            raise OpenAIError(503, problem, type_="server_error", openai_code="unavailable")
        ctx = make_ctx(request)
        access = ctx.access
        if not access.admitted or access.surface is not ConnectionSurface.CONTROL:
            raise OpenAIError(401, "Unauthorized", type_="authentication_error")
        binding = agent_binding(ctx)
        if binding is not None and binding.recognized:
            # Any binding but ``unbound``, as ``tools.invoke`` and
            # ``/api/elevated-mode`` refuse: an agent's token, a process the
            # gateway spawned, or a local caller while an agent's shell runs
            # (the exec window). An agent driving turns through the API would
            # run them outside its own turn's policy, budget and
            # ``allow_agents``; a person's client caught by the window retries.
            raise OpenAIError(
                403,
                "Not available to an agent",
                type_="permission_error",
                openai_code="agent_caller",
            )
        return ctx

    async def models(request: Request) -> JSONResponse:
        try:
            ctx = admit(request)
            ids = await reachable_agent_ids(ctx, agent_registry, config)
        except OpenAIError as exc:
            return exc.response()
        except Exception as exc:  # noqa: BLE001 - logged redacted, answered generically
            return _internal(exc).response()
        return JSONResponse(models_payload(ids, int(time.time())))

    # The per-minute window inbound hooks are limited with, one per key name, so a
    # new key under the same name does not start a fresh minute.
    key_windows = HookGuards()

    def check_key_rate(key: GatewayApiKeyConfig | None) -> None:
        """Count this request against its key's own limit; ``OpenAIError`` past it."""
        if key is None or key.rate_limit_per_minute is None:
            return
        wait_s = key_windows.throttled(key.name, key.rate_limit_per_minute)
        if wait_s is not None:
            raise OpenAIError(
                429,
                f"This API key is limited to {key.rate_limit_per_minute} requests per minute; "
                "retry later",
                type_="rate_limit_error",
                openai_code="rate_limit_exceeded",
                retry_after_s=retry_after_seconds(int(wait_s * 1000)),
            )

    in_flight = 0
    reading = 0

    async def completions(request: Request) -> Response:
        nonlocal reading
        try:
            ctx = admit(request)
            key = admitted_api_key(config, request, extract_http_token(request))
            check_key_rate(key)
            http = config.gateway.http
            # The body first: a slot is held only by a request whose body has
            # arrived, so slow uploads cannot keep every slot without a turn.
            # Bodies being read have a cap of their own (the same number), so
            # at most that many are buffered at once whatever the turns do.
            # No ``await`` from this check to the increment below.
            if reading >= http.max_concurrent_completions:
                raise OpenAIError(
                    429,
                    f"Too many request bodies being read (max {http.max_concurrent_completions}); "
                    "retry later",
                    type_="rate_limit_error",
                    openai_code="rate_limit_exceeded",
                )
            reading += 1
            try:
                raw = await read_bounded_body(
                    request, limit=http.max_body_bytes, timeout_s=http.read_timeout_s
                )
            finally:
                reading -= 1
            try:
                body = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise OpenAIError(400, "Invalid JSON body") from exc
            if not isinstance(body, dict):
                raise OpenAIError(400, "body must be a JSON object")
        except OpenAIError as exc:
            return exc.response()
        except Exception as exc:  # noqa: BLE001 - logged redacted, answered generically
            return _internal(exc).response()

        owner = session_owner_of(key)

        async def run(stream: _CompletionStream | None = None) -> JSONResponse:
            nonlocal in_flight
            # No ``await`` from this check to the increment below.
            if in_flight >= http.max_concurrent_completions:
                return openai_error_response(
                    429,
                    f"Too many completions in flight (max {http.max_concurrent_completions}); "
                    "retry later",
                    type_="rate_limit_error",
                    openai_code="rate_limit_exceeded",
                )
            in_flight += 1
            try:
                return await _complete(ctx, request, body, stream, owner)
            except OpenAIError as exc:
                return exc.response()
            except Exception as exc:  # noqa: BLE001 - logged redacted, answered generically
                return _internal(exc).response()
            finally:
                in_flight -= 1

        if body.get("stream") is True:
            options = body.get("stream_options")
            return _CompletionStream(
                run, isinstance(options, dict) and options.get("include_usage") is True
            )
        return await run()

    async def _complete(
        ctx: Any,
        request: Request,
        body: dict[str, Any],
        stream: _CompletionStream | None,
        owner: str | None,
    ) -> JSONResponse:
        client_tools = check_supported_params(body)
        model = body.get("model")
        agent_id = agent_id_for_model(model)
        if agent_id not in await reachable_agent_ids(ctx, agent_registry, config):
            raise _model_not_found(str(model))
        session_key, stateless = session_key_for(
            agent_id,
            request.headers.get(SESSION_KEY_HEADER),
            body.get("user"),
            user_key=lambda: user_key(owner),
        )
        messages = body.get("messages")
        message = build_turn_message(messages, stateful=not stateless)
        # Completing a client call without resending definitions must not
        # re-enable local dispatch for the result.
        if (
            client_tools is None
            and isinstance(messages, list)
            and messages[-1]["role"] in ("tool", "function")
        ):
            client_tools = ClientTools([], "none")
        model_override = model_override_for(request.headers.get(MODEL_HEADER))
        # Check on every request, even if the provider confirmed the id before a reload.
        allowed = config.gateway.http.model_override_allowlist
        if model_override is not None and allowed is not None and model_override not in allowed:
            raise OpenAIError(
                403,
                "X-AgentOS-Model is not allowed for this model",
                type_="permission_error",
                openai_code="model_override_denied",
            )

        from agentos.gateway.agent_surface import AgentBinding
        from agentos.gateway.rpc_models import active_provider_id

        # Never the operator's turn, whatever the caller proved.
        turn_ctx = rpc_ctx(
            replace(ctx.access, agent=AgentBinding(via="unbound"), operator_via=None),
            "openai",
        )
        if turn_ctx.session_manager is None or turn_ctx.task_runtime is None:
            raise OpenAIError(503, "The gateway cannot run turns right now", type_="server_error")
        if (
            model_override is not None
            and (active_provider_id(turn_ctx), model_override) not in confirmed_models
        ):
            # Before the session, the turn or a streamed header exists.
            provider = await check_model_override(turn_ctx, model_override)
            confirmed_models.add((provider, model_override))
        headers = {} if stateless else {"X-AgentOS-Session-Key": session_key}
        events = _TurnEvents(stream=stream)
        task_id: str | None = None
        record: Any = None
        # Names this request's turn before its id is known: a request
        # cancelled after the turn was queued but before ``_start_turn``
        # returned still finds and cancels it.
        turn_key = f"openai:{uuid.uuid4().hex}"
        if stateless:
            throwaways.inflight.add(session_key)
        try:
            task_id = await _start_turn(
                turn_ctx,
                session_key,
                agent_id,
                message,
                events,
                stateless=stateless,
                owner=owner,
                turn_key=turn_key,
                client_tools=client_tools,
                model_override=model_override,
            )
            if stream is not None:
                stream.start(task_id, str(model).strip(), headers)
            record = await _wait(turn_ctx, task_id, request)
        finally:
            # Every exit: the answer, an error, the timeout, the client gone,
            # or this request cancelled. The cleanup runs as its own task, so
            # a cancelled request cannot lose it halfway.
            if record is None or stateless:
                await throwaways.settle(
                    turn_ctx,
                    task_id=task_id if record is None else None,
                    session_key=session_key if stateless else None,
                    turn=(session_key, turn_key) if record is None and task_id is None else None,
                )
        status = getattr(record, "status", None)
        # The ledger decides, not the event stream: an error the engine
        # reported and recovered from (a provider fallback) is not a failure
        # when the turn still finished and answered.
        if str(status) != "succeeded" or events.done is None:
            raise _turn_failure(status, events, record)
        from agentos.chat.display_text import strip_assistant_text

        text = strip_assistant_text(str(getattr(events.done, "text", "") or ""))
        payload = completion_payload(
            task_id=task_id, model=str(model).strip(), text=text, done=events.done
        )
        if client_tools is not None:
            calls = client_tools.calls
            legacy = body.get("functions") is not None
            if (client_tools.choice == "required" and not calls) or (
                client_tools.single_call and len(calls) > 1
            ):
                raise OpenAIError(
                    502,
                    "Provider did not honor the requested function choice",
                    type_="server_error",
                    openai_code="invalid_client_tool_call",
                )
            if calls:
                choice = payload["choices"][0]
                choice["message"]["content"] = text or None
                functions = [
                    {
                        "name": call.tool_name,
                        "arguments": json.dumps(call.arguments, allow_nan=False),
                    }
                    for call in calls
                ]
                if legacy:
                    choice["finish_reason"] = "function_call"
                    choice["message"]["function_call"] = functions[0]
                else:
                    choice["finish_reason"] = "tool_calls"
                    choice["message"]["tool_calls"] = [
                        {"id": call.tool_use_id, "type": "function", "function": fn}
                        for call, fn in zip(calls, functions, strict=True)
                    ]
        log.info(
            "openai_compat.completed",
            agent_id=agent_id,
            stateless=stateless,
            task_id=task_id,
            model_override=model_override,
        )
        return JSONResponse(payload, headers=headers)

    async def _start_turn(
        turn_ctx: Any,
        session_key: str,
        agent_id: str,
        message: str,
        events: _TurnEvents,
        *,
        stateless: bool,
        owner: str | None,
        turn_key: str,
        client_tools: ClientTools | None,
        model_override: str | None = None,
    ) -> str:
        from agentos.chat.conversation import ChatSendRequest, sessions_send_params
        from agentos.chat.source import chat_source_metadata
        from agentos.gateway.rpc import RpcHandlerError
        from agentos.gateway.rpc_sessions import _sessions_send_impl

        try:
            if stateless:
                owner = None  # nobody can name it, and the sweep looks for the plain mark
            origin = dict(API_SESSION_ORIGIN)
            if owner is not None:
                origin[SESSION_KEY_NAME] = owner
            async with creating:
                session, _created = await turn_ctx.session_manager.get_or_create(
                    session_key=session_key, agent_id=agent_id, origin=origin
                )
            if not may_continue_session(getattr(session, "origin", None), owner):
                # Made elsewhere (the console, a channel, an agent tool) under a
                # key that matches the prefix: never this API's to write to. Or
                # with another credential, for a key kept to its own sessions.
                raise _invalid_session_key(f"agent:{agent_id}:{API_SESSION_PREFIX}")
            params = sessions_send_params(
                ChatSendRequest(
                    session_key=session_key,
                    message=message,
                    # Its own turn, after whatever the session is running. A
                    # throwaway turn leaves nothing in long-term memory.
                    extra={"queueMode": "followup", "noMemoryCapture": stateless},
                ),
                chat_source_metadata(
                    caller_kind=API_CALLER_KIND,
                    channel_kind="openai",
                    channel_id=f"openai:{agent_id}",
                    sender_id="openai",
                    source_kind="openai",
                    source_name="OpenAI API",
                ),
            )
            # Recorded on the turn's task (``task_with_idempotency_key``).
            params["_idempotency"] = {"key": turn_key}
            result = await _sessions_send_impl(
                params,
                turn_ctx,
                stream_event_sink=events,
                authority=STATELESS_TURN_AUTHORITY if stateless else API_TURN_AUTHORITY,
                api_turn=True,
                client_tools=client_tools,
                # This turn only: the session's own model is left as it was.
                model_override=model_override,
            )
        except OpenAIError:
            raise
        except RpcHandlerError as exc:
            if exc.code in ("QUEUE_FULL", "QUEUE_FULL_DIRTY"):
                raise OpenAIError(
                    429,
                    "This session has too many queued turns; retry later",
                    type_="rate_limit_error",
                    openai_code="queue_full",
                ) from exc
            if exc.code == "GATEWAY_RESTARTING":
                raise OpenAIError(
                    503, "The gateway is restarting; retry in a moment", type_="server_error"
                ) from exc
            raise _internal(exc) from exc
        except Exception as exc:  # noqa: BLE001 - logged redacted, answered generically
            raise _internal(exc) from exc
        task_id = result.get("task_id") if isinstance(result, dict) else None
        if not isinstance(task_id, str) or not task_id:
            raise OpenAIError(500, "The turn did not start", type_="server_error")
        return task_id

    async def _wait(turn_ctx: Any, task_id: str, request: Request) -> Any:
        """The turn's record; ``OpenAIError`` on the timeout or when the client is gone."""
        waiter = asyncio.ensure_future(turn_ctx.task_runtime.wait(task_id, timeout=timeout_s))
        gone = asyncio.ensure_future(_client_gone(request))
        try:
            await asyncio.wait({waiter, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for pending in (waiter, gone):
                pending.cancel()
            await asyncio.gather(waiter, gone, return_exceptions=True)
        if waiter.done() and not waiter.cancelled():
            exc = waiter.exception()
            if isinstance(exc, TimeoutError):
                raise OpenAIError(
                    504,
                    f"The agent did not answer within {timeout_s:g}s; its turn was cancelled",
                    type_="server_error",
                    openai_code="timeout",
                ) from exc
            return waiter.result()
        # Nobody is left to read the answer: the caller's ``finally`` cancels the turn.
        log.info("openai_compat.client_gone", task_id=task_id)
        raise OpenAIError(499, "Client closed the request", openai_code="client_closed")

    app.router.routes.append(Route(MODELS_PATH, models, methods=["GET"]))
    app.router.routes.append(Route(COMPLETIONS_PATH, completions, methods=["POST"]))
    log.info("openai_compat.enabled", models=MODELS_PATH, completions=COMPLETIONS_PATH)
    return True


def _internal(exc: BaseException) -> OpenAIError:
    from agentos.redact import redact_sensitive_text

    log.warning(
        "openai_compat.failed",
        error_type=type(exc).__name__,
        error=(redact_sensitive_text(str(exc)) or "")[:300],
    )
    return OpenAIError(500, "The request could not be handled", type_="server_error")


async def _client_gone(request: Request) -> None:
    """Return once the client disconnects (the body is already read)."""
    while True:
        message = await request.receive()
        if message.get("type") == "http.disconnect":
            return


#: Candidates for the throwaway sessions (SQL ``GLOB``, case-sensitive). ``*``
#: spans colons, so a client-named ``agent:<id>:openai-x:openai:y`` matches
#: too: :data:`_THROWAWAY_KEY` decides.
_THROWAWAY_KEY_GLOB = "agent:*:openai:*"
#: ``agent:<agent_id>:openai:<uuid hex>``, exactly what :func:`session_key_for` makes.
_THROWAWAY_KEY = re.compile(r"agent:[^:]+:openai:[0-9a-f]{32}")
#: Rows read per page while sweeping.
_SWEEP_PAGE = 200


class _Throwaways:
    """Throwaway sessions, removed on every path.

    A request settles its own (:meth:`settle`) in a task held here, so a
    cancelled request cannot drop the delete halfway. A delete that fails is
    logged and retried every :data:`DISCARD_RETRY_S` (up to
    :data:`DISCARD_RETRIES` times), and :meth:`boot_sweep` removes whatever
    a crash or restart left, at startup. Turn recovery never resumes an API
    turn (its source kind is not a user-facing one), so a leftover's turn is
    not run again either.
    """

    def __init__(self, internal_ctx: Callable[[], Any]) -> None:
        self._internal_ctx = internal_ctx
        #: Throwaway keys of requests still running: never swept from under them.
        self.inflight: set[str] = set()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._retrying = False

    def _hold(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task: asyncio.Task[Any] = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def settle(
        self,
        ctx: Any,
        *,
        task_id: str | None,
        session_key: str | None,
        turn: tuple[str, str] | None = None,
    ) -> None:
        """Cancel the unfinished turn *task_id* and delete *session_key*, to the end.

        *turn* is ``(session key, turn key)`` of a request that ended before
        it learned its turn's id: that turn, if it was queued, is cancelled too.
        """
        await asyncio.shield(self._hold(self._settle(ctx, task_id, session_key, turn)))

    async def _settle(
        self,
        ctx: Any,
        task_id: str | None,
        session_key: str | None,
        turn: tuple[str, str] | None = None,
    ) -> None:
        try:
            if task_id is None and turn is not None:
                with contextlib.suppress(Exception):
                    handle = await ctx.task_runtime.task_with_idempotency_key(*turn)
                    task_id = getattr(handle, "task_id", None)
            if task_id is not None:
                with contextlib.suppress(Exception):
                    await ctx.task_runtime.cancel(
                        task_id=task_id, source="openai_compat", reason="request_ended"
                    )
            if session_key is not None and not await _discard_session(ctx, session_key):
                self._retry_later()
        finally:
            if session_key is not None:
                self.inflight.discard(session_key)

    def _retry_later(self) -> None:
        if not self._retrying:
            self._retrying = True
            self._hold(self._retry())

    async def _retry(self) -> None:
        try:
            for _ in range(DISCARD_RETRIES):
                await asyncio.sleep(DISCARD_RETRY_S)
                if await self.sweep() == 0:
                    return
        finally:
            self._retrying = False

    async def sweep(self) -> int:
        """Delete every throwaway session no request is using; return how many failed.

        Only keys of the exact throwaway shape carrying the API's origin mark:
        a stateful session whose client-chosen name merely contains
        ``:openai:`` is never touched. Paged, so rows skipped on one page
        (in use, unmarked, another shape) never hide later ones.
        """
        try:
            ctx = self._internal_ctx()
            storage = _session_storage(ctx)
            lister = getattr(storage, "list_sessions_by_key_glob", None)
            if not callable(lister):
                return 0
        except Exception as exc:  # noqa: BLE001 - retried later, never fatal
            log.warning("openai_compat.sweep_failed", error_type=type(exc).__name__)
            return 1
        failed = 0
        after = ""
        while True:
            try:
                nodes = await lister(_THROWAWAY_KEY_GLOB, after=after, limit=_SWEEP_PAGE)
            except Exception as exc:  # noqa: BLE001 - retried later, never fatal
                log.warning("openai_compat.sweep_failed", error_type=type(exc).__name__)
                return failed + 1
            for node in nodes:
                key = str(getattr(node, "session_key", ""))
                after = max(after, key)
                if (
                    not _THROWAWAY_KEY.fullmatch(key)
                    or key in self.inflight
                    or getattr(node, "origin", None) != API_SESSION_ORIGIN
                ):
                    continue
                if await _discard_session(ctx, key):
                    log.info("openai_compat.swept", session_key=key)
                else:
                    failed += 1
            if len(nodes) < _SWEEP_PAGE:
                return failed

    async def boot_sweep(self) -> None:
        """At startup: remove the throwaway sessions a crash or restart left."""
        if await self.sweep():
            self._retry_later()


def _session_storage(ctx: Any) -> Any:
    from agentos.gateway.session_services import get_session_storage

    return get_session_storage(getattr(ctx, "session_manager", None))


async def _discard_session(turn_ctx: Any, session_key: str) -> bool:
    """Delete a throwaway session (cancelling its turn if it still runs).

    The background processes its turn left running are ended first: nothing a
    throwaway turn does may outlive its session. Returns whether it is gone; a
    failure is logged, never raised.
    """
    from agentos.gateway.rpc_sessions import _handle_sessions_delete
    from agentos.tools.builtin.shell import end_session_processes

    try:
        await end_session_processes(session_key)
    except Exception as exc:  # noqa: BLE001 - the delete still goes ahead
        log.warning("openai_compat.process_end_failed", error_type=type(exc).__name__)
    try:
        result = await _handle_sessions_delete({"key": session_key}, turn_ctx)
    except Exception as exc:  # noqa: BLE001 - the answer is already decided
        errors = [type(exc).__name__]
    else:
        errors = list(result.get("errors") or []) if isinstance(result, dict) else []
    if errors:
        log.warning(
            "openai_compat.discard_failed",
            session_key=session_key,
            errors=[public_error_text(str(error))[:200] for error in errors[:3]],
        )
        return False
    return True


__all__ = [
    "API_CALLER_KIND",
    "API_SESSION_ORIGIN",
    "API_SESSION_PREFIX",
    "API_TURN_AUTHORITY",
    "COMPLETIONS_PATH",
    "MODELS_PATH",
    "MODEL_HEADER",
    "MODEL_PREFIX",
    "STATELESS_TURN_AUTHORITY",
    "OpenAIError",
    "SESSION_KEY_HEADER",
    "agent_id_for_model",
    "build_turn_message",
    "check_model_override",
    "check_supported_params",
    "may_continue_session",
    "enabled_agent_ids",
    "reachable_agent_ids",
    "model_override_for",
    "public_error_text",
    "read_bounded_body",
    "register_openai_compat_routes",
    "session_key_for",
    "user_hash_key",
]
