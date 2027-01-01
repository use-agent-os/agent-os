# HTTP API

The AgentOS gateway is a [Starlette](https://www.starlette.io/) ASGI
application that exposes a **REST HTTP API** alongside its streaming WebSocket.
Every AgentOS surface — CLI, Web UI, channels, and external clients — talks to
this same gateway, so the HTTP endpoints below are a stable integration point
for your own applications and automation.

Use this page when you want to call AgentOS from an external app, script, or
service instead of the CLI.

## Base URL and Auth

The gateway binds to loopback by default:

```text
http://127.0.0.1:18791
```

**On the default loopback bind, no token is required.** The gateway ships with
`auth.mode = "none"`, and a loopback peer is admitted as a Control connection,
so `curl http://127.0.0.1:18791/api/...` works with no credentials.

A token is only enforced when `auth.mode = "token"`. A public address
(`0.0.0.0` / LAN) needs that mode or `trusted-proxy`: the startup guard
refuses to serve an unauthenticated public bind, and a token is
auto-generated when unset. See [`gateway.md`](gateway.md) for bind safety and
[`remote-access.md`](remote-access.md) for tunnels and reverse proxies.

When auth is enabled, send the token via HTTP headers (checked in order):

```text
Authorization: Bearer <token>
X-Agentos-Token: <token>
```

> **Note:** Query-string tokens (`?token=<token>`) are rejected (`401 Unauthorized`). Passing tokens in URL query parameters is not supported to prevent token leaks in access logs, browser history, and HTTP referrers.

The gateway implements exactly three auth modes — `none`, `token`, and
`trusted-proxy`. Any other value (including the never-implemented `"password"`,
or a typo like `"tokenn"`) is refused when the config loads rather than silently
admitting every request; the startup error names the supported modes.

`trusted-proxy` admits a request only when the transport peer is listed in
`auth.trusted_proxy` (IP literals or CIDR blocks such as `10.0.0.0/8`,
comma-separated). `X-Forwarded-For` is read only from such a peer and walked
right to left, skipping trusted hops; an address naming the gateway host
itself is ignored as spoofed.

### Failed-auth rate limiting

A *wrong* token counts against a budget per client address, shared by HTTP
and the WebSocket: ten failures within 60 seconds lock that address out for
five minutes, whatever `Origin` header its attempts carry. A locked-out
client gets `429` with `Retry-After` (seconds) and

```json
{"error": "Too many failed authentication attempts", "code": "RATE_LIMITED",
 "details": {"code": "AUTH_RATE_LIMITED", "retry_after_ms": 299000}}
```

even when it presents the right token. A request with no token is a plain
`401` and never counts. A loopback address is never locked out (each failure
is answered after a delay growing from 250 ms to 5 s), but browser requests
(those carrying `Origin`) are also counted in a second budget per address,
shared by every `Origin` value and never exempt, so a page in your own
browser cannot guess the token from loopback, and rotating `Origin` gains
nothing. Behind a proxy on the same host every client looks like loopback:
list the proxy in `auth.trusted_proxy` (its `X-Forwarded-For` then names the
client) or set `exempt_loopback = false`. Settings:

```toml
[auth.rate_limit]
enabled = true
max_failures = 10
window_seconds = 60
lockout_seconds = 300
exempt_loopback = true
```

`/health`, `/ready` and `/startupz` never require a token. Browser requests
that carry an `Origin` header follow the gateway's origin policy on every bind
— declared origins, a private address opened as itself, or a loopback origin
on this machine — and CORS reflects only those origins, never `*`; see
[Gateway → Browser origins](gateway.md#browser-origins).

Two route families authenticate themselves instead of with the gateway token:
ticketed downloads (`/api/v1/artifacts/download/...`, the ticket is the
credential) and inbound webhooks (`/api/v1/hooks/...`, their own `[hooks]
token`).

## Plugin endpoints

Enabled plugins can register [HTTP routes](cli.md#enabling-a-plugin) at
`POST /api/v1/plugins/<plugin>/<path>`. Only a direct local connection
with the desktop app's spawn secret in `X-AgentOS-Operator-Secret` can
call them. Normal gateway authentication also applies. A paired device,
agent or forwarded request receives `403`. Send a JSON object of at most
1 MiB within 30 seconds. The result is a JSON object. Unknown paths return
`404`, invalid bodies `400`, timeouts `408`, oversized bodies `413` and
handler failures `500`. Handlers run inside the gateway with its privileges.

## Device Pairing (browsers)

With `[auth.devices] mode = "required"`, a browser on another machine pairs a
passkey and takes a cookie session through these routes; see
[Remote access → Pairing a browser](remote-access.md#pairing-a-browser). They
take the gateway token like any `/api/` route, are exempt from the device
check (they are how a browser passes it), and need `[gateway] public_origin`
to be an https origin (`409 devices.web_unavailable` otherwise). The request
`Origin` must be that origin (`403 devices.origin`). Binary fields are
base64url. Errors are `{error, code}`; failed codes and assertions count
against `[auth.rate_limit]` (`429 AUTH_RATE_LIMITED`).

| Method | Path | Body | Result |
| --- | --- | --- | --- |
| `POST` | `/api/v1/devices/session/begin` | none | `{challenge, rpId, expiresAt}`: a single-use WebAuthn challenge (120 s) for either call below. |
| `POST` | `/api/v1/devices/enroll/complete` | `code`, `challenge`, `pubkey` (the passkey's P-256 or RSA public key, SPKI DER), `clientDataJSON`, `credentialId`, `label?` | `{deviceId, label, gatewayId, epoch}`: spends the pairing code and pairs the passkey. Sets no cookie. `403 devices.code_invalid`, `400 devices.challenge_invalid`, `400 devices.key_format`, `409 devices.vault_locked`. The device's name is the label the code was minted with; `label` is used only when that was empty. A passkey that cannot be paired is refused once the code has matched and before it is spent: `409 devices.already_paired` (this key, or this `credentialId`, is paired already), `409 devices.key_revoked`, `409 devices.full`; `500 devices.not_saved` when the file could not be written. |
| `POST` | `/api/v1/devices/session/complete` | `challenge`, `credentialId`, `authenticatorData`, `clientDataJSON`, `signature` | `{deviceId, label, expiresAt}` and `Set-Cookie: __Host-agentos-device` (`HttpOnly; Secure; SameSite=Strict`). The assertion must be user-verified. `401 devices.assertion_invalid`. |
| `POST` | `/api/v1/devices/session/end` | none | `{ended}`: ends the cookie's session and clears the cookie. Every chat that session unlocked locks again ([remote access](remote-access.md#chats-from-a-browser)). |

A browser's cookie session does not carry a signature. `POST
/api/approvals/resolve` and `POST /api/elevated-mode` therefore refuse it
(`device.signature_required`); the console answers approvals over the
WebSocket, as signed requests.

## Liveness and Readiness

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health`, `/healthz` | Liveness probe — `{"ok": true, "status": "live"}`. |
| `GET` | `/ready`, `/readyz` | Readiness probe — `{ready, state, failing, startup, safe_mode, drain_budget_ms, uptime_ms}`; `state` is `starting`, `ready`, `draining` or `safe_mode`. `503` while starting or draining, `200` when ready and in safe mode. `failing` also lists down channels as `channel:<name>` without making the gateway unready. The older `status` field mirrors `state`. |
| `GET` | `/startupz` | Startup probe — `200` once every boot sidecar settled (channels started, router preloaded), `503` with the `pending` list before. |

These require no auth and are safe for load balancers and container probes.
The full supervisor contract (WebSocket refusal during boot, the `shutdown`
event, exit code `78`) is in [`gateway.md`](gateway.md#supervisor-contract).

## Core Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/config` | Effective gateway configuration. |
| `GET` | `/api/system/status` | Version, uptime, active provider, auth mode, plus `circuitBreaker` (the active provider's breaker) and `circuitBreakers` (every tracked provider). |
| `GET` | `/api/sessions` | List sessions. |
| `POST` | `/api/chat` | Send a chat turn. Body: `message` (required), `sessionKey` (optional). |
| `GET` | `/api/chat/history?sessionKey=<key>` | Fetch a session transcript. |
| `GET` | `/api/agents` | List durable agents. |
| `GET` | `/api/cron` | List scheduled jobs. |
| `GET` | `/api/usage` | Token usage and cost breakdown. |
| `GET` | `/metrics` | Prometheus metrics exposition (`observability.metrics_path`). |
| `POST` | `/api/v1/rpc` | Call an allowlisted RPC method: `{id?, method, params?}` → `{id, ok, payload \| error}`. See [RPC over HTTP](#rpc-over-http). |

## Channels

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/channels/status` | Channel connection status. |
| `POST` | `/api/channels/logout` | Log a channel out. |

## Approvals and Permissions

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/approvals` | Pending approvals + current mode/patterns. |
| `POST` | `/api/approvals/settings` | Set mode (`prompt` / `auto-approve` / `auto-deny`). |
| `POST` | `/api/approvals/resolve` | Approve or deny a pending item (optional `payload` object carries ACP form answers; optional `reason` on a denial, which the agent reads as `Denied by owner: "<reason>"`; a reason that says "denied by" or starts "approved by"/"allowed by", in any spelling, is refused). An item already answered the same way is accepted; one answered the other way is refused with `400` and `code: "approval.answer_conflict"` (`details.decision` = the answer that stands). |
| `POST` | `/api/elevated-mode` | Set a session's [permission mode](approvals-and-permissions.md#permission-modes) (admitted Control connection only). Body: `sessionKey` and `permissionMode` (`ask`, `auto`, `bypass`; `default` or empty clears the session's mode so `permissions.mode` applies). Older clients send `mode` instead (`off`, `on`, `bypass`, `full`, where `on` is ask, `bypass` is auto and `full` is bypass); `permissionMode` wins when both are sent. Answers `{sessionKey, mode, permissionMode, resolvedPending}`: `permissionMode` is the mode's name or `default`, and `resolvedPending` counts the waiting prompts that setting `bypass` approved (`auto` leaves them waiting). A paired browser's passkey session may only clear the mode: anything else answers `403` with `code: device.signature_required`. |

`GET /api/approvals` serializes every pending command and its arguments, so it
is rate limited per client IP like the rest of `/api/*` — just in its own
bucket, because consoles read it on every reconnect, window focus and resolve
(older consoles still poll it every 1.5s). The cap is
`AGENTOS_RATE_APPROVALS_MAX_REQUESTS` (default 300 per
`AGENTOS_RATE_WINDOW_SECONDS`, i.e. 300/min), which clears several open tabs.
Raise it only if you run more consoles than that against one gateway.

Queue changes are also pushed over the WebSocket to Control connections (never
to channel or node connections, nor to a connection holding an agent token),
for every namespace (`exec`, `plugin`, `acp`, `acp_elicitation`):

- `approval.requested` — `{id, namespace, session_key, audience_session_keys,
  created_at, expires_at, summary, tool, command, approval}` (fields that do
  not apply are omitted; `approval` is the item exactly as `GET /api/approvals`
  lists it, with the same audience as `audienceSessionKeys`).
  `audience_session_keys` is the requesting session followed by the sessions
  that spawned it, so a parent session's view can match a child's prompt.
- `approval.resolved` — `{id, namespace, decision, resolved_by, resolved_at}`,
  `decision` being `approved`, `denied`, `expired` or `cancelled` (its run was
  aborted); `resolved_by` is `operator`, `policy`, `session_elevation`,
  `timeout`, `abort` or `system`. The gateway sweeps the queue every 30 s, so
  an expiry is announced even when nothing waits on the prompt.

A row an `auto-approve` / `auto-deny` policy settles in the same call that
queued it is not announced at all. Use the REST list once per (re)connect to
catch up on what happened while the socket was down.

## Files and Media

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/v1/files/upload` | Upload a file; returns an opaque id for `chat.send`. |
| `GET`, `HEAD` | `/api/v1/artifacts/download/{conn_id}/{ticket}` | Fetch an artifact or attachment through a ticket minted with the `artifacts.download` RPC, or a workspace image or PDF through one minted with `workspace.files.download`. No `Authorization` header. |
| `GET` | `/api/v1/attachments/{sha256}?sessionKey=` | Deprecated: fetch an attachment by content hash. |
| `GET` | `/api/v1/artifacts/{artifact_id}?sessionKey=` | Deprecated: fetch a generated artifact. |
| `GET` | `/api/audio/transcribe` | Say who would transcribe: `{"available", "provider"}`, where `provider` is `agentos`, `elevenlabs` or `null`. |
| `POST` | `/api/audio/transcribe` | Transcribe audio to text. Multipart, field `file`. Uses the AgentOS speech service when `AGENTOS_API_KEY` is set, otherwise the configured audio provider when `audio.enabled` is on. |

### Ticketed downloads

Over the WebSocket, ask for a download URL:

```json
{"type": "req", "id": "1", "method": "artifacts.download",
 "params": {"session_key": "agent:main:webchat:default",
            "artifact_id": "art-…", "transport": "http"}}
```

Use `attachment_sha256` (plus the display `name` and `mime`) instead of
`artifact_id` for a file a user attached. The answer carries `url`
(`/api/v1/artifacts/download/<conn_id>/<ticket>`), `expiresAt` (epoch ms),
`ttlSeconds`, `name`, `mime` and `size`. The ticket is 32 random bytes, lives
five minutes, is bound to the WebSocket connection that minted it and dies
when that connection closes; a connection holds at most 128 live tickets (the
oldest goes first). The URL works for `<img>`, `<audio>`, `fetch()` and plain
links without a header.

The route answers `HEAD`, one byte range (`Range: bytes=0-1023` → `206`;
several ranges get the whole file), and `?variant=thumbnail` for a PNG, JPEG or
WebP still image: a PNG no larger than 1200 px on its longest side. Every response carries `Content-Security-Policy: default-src
'none'; sandbox`, `Content-Disposition: attachment`, `Cache-Control: no-store`
and `X-Content-Type-Options: nosniff`, so an HTML or SVG file opened directly
cannot run script. An unknown, expired, revoked or foreign ticket is `404`; a
file that no longer matches its recorded hash is `409` with
`details.code = "INTEGRITY_ERROR"` (the RPC answers `INTERNAL_ERROR` with the
same reason), and a thumbnail of anything else `415` with
`details.code = "UNSUPPORTED_MEDIA_TYPE"`.

The `?sessionKey=` routes keep working for this release, with a deprecation
line in the log the first time each is used, and go away in the next. Turn
them off now with `[artifacts] legacy_session_key_urls = false`.

## RPC over HTTP

`POST /api/v1/rpc` calls one gateway RPC method without a WebSocket, behind the
same bearer auth, origin guard and rate limits as the other `/api/*` routes:

```sh
curl -X POST -H "Authorization: Bearer $AGENTOS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"id": "1", "method": "sessions.list", "params": {"limit": 5}}' \
  http://127.0.0.1:18791/api/v1/rpc
```

The body is `{id?, method, params?}` (`id` a string or integer, echoed back;
`params` an object). The answer is the WebSocket `res` frame without its
`type`: `{"id", "ok": true, "payload"}` with `200`, or `{"id", "ok": false,
"error": {code, message, details, retryable, retry_after_ms}}` with a status
from the error's category:

| Category | Status |
| --- | --- |
| `INVALID_REQUEST` | `400` |
| `UNAUTHORIZED`, `FORBIDDEN` | `403` |
| `NOT_FOUND`, `METHOD_NOT_FOUND` | `404` |
| `RATE_LIMITED` | `429` |
| `UNAVAILABLE` | `503` |
| `INTERNAL_ERROR` and anything else | `500` |

Only an allowlist is reachable: reads (`health`, `status`, `config.get`,
`sessions.list`/`get`/`preview`/`resolve`, `chat.history`, `models.list`,
`usage.*`, `activity.inbox`, `agents.list`, `skills.list`, `cron.list`,
`channels.status`, `doctor.status`, `acp.*` status, ...) and mutations that
create, rename or send without deleting anything (`chat.send`,
`sessions.send`, `sessions.create`, `sessions.rename`, `sessions.pin`,
`*.abort`). `chat.send` and
`sessions.send` start an agent turn with the same options as over the
WebSocket, including a permission mode the request asks for (`_source.permissionMode`: `ask`, `auto` or `bypass`; the older `_source.elevated` token still works), so the
token must be treated as full owner access (everything you can do) either way. Configuration
writes, secrets and environment variables, trading and wallets, restarts,
deletes and approval decisions stay on the WebSocket. Any other method answers `403` with `error.code = "FORBIDDEN"` and
`details.code = "METHOD_NOT_ALLOWED_OVER_HTTP"`. The full list is
`HTTP_RPC_METHODS` in
[`src/agentos/gateway/http_rpc.py`](https://github.com/use-agent-os/agent-os/blob/main/src/agentos/gateway/http_rpc.py).

## Direct tool calls

`POST /api/v1/tools/invoke` runs one tool without an LLM turn (bearer auth,
Control surface; refused with `403` to a paired browser's passkey session):

```sh
curl -X POST -H "Authorization: Bearer $AGENTOS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"tool": "web_search", "args": {"query": "agentos release notes"}}' \
  http://127.0.0.1:18791/api/v1/tools/invoke
```

Body: `tool` (required), `args` (object), `action` (merged into `args` for
tools that take one), `session_key` (runs the tool in that session's context
and agent), `idempotency_key`, `dry_run`.

Errors have the typed shape `{"ok": false, "error", "code", "details"}`: `code`
is a category (`INVALID_REQUEST`, `FORBIDDEN`, `NOT_FOUND`, …) and
`details.code` the specific reason.

| Status | Meaning |
| --- | --- |
| `200` `{"ok": true, "result": …}` | The tool ran. A tool that ran and failed answers `200` with `ok: false` and the tool's error class. |
| `200` `{"dryRun": true, "allowed": …, "policy": {…}}` | `dry_run`: the resolved policy (profile, caller, sandboxed, read-only, may-require-approval); the tool did not run. The configured tool hooks' `before_tool` runs, so a hook's block shows as `allowed: false` (`errorClass: "ToolHookBlocked"`). |
| `403` `FORBIDDEN` / `POLICY_DENIED` | The configured tool policy (`[tools]` profile/allow/deny, the agent's own entry) or a configured tool hook refuses it; `details.error_class` names the refusal (`ToolHookBlocked` for a hook). |
| `403` `FORBIDDEN` / `APPROVAL_REQUIRED` | The tool needs a human approval. HTTP calls run unattended, so the tool refuses as on any unattended run; `details.approval_id` is included when it queued one. |
| `400` `INVALID_REQUEST` | Bad body, an argument that writes a file (`output_path`, `save_path`, `output_file`, `destination`, …), refused for every tool, or arguments that do not match the tool's schema (`details.error_class = "ToolArgumentsRejected"`, the message names each failing argument). |
| `404` `NOT_FOUND` | Unknown tool **or** one the endpoint does not run — the two look the same. |
| `409` `INVALID_REQUEST` / `REQUEST_CONFLICT` | The `idempotency_key` was used for a different request in the last ten minutes (a repeat of the same request replays its first answer with `idempotentReplay: true`). |
| `504` `UNAVAILABLE` / `TOOL_TIMEOUT` | The tool did not finish within the tool timeout. |

**Tool hooks.** The call runs through the gateway's configured tool hooks, the
same ones agent turns run, once per request. The policy is checked on the
arguments as you sent them before any hook runs: a call it refuses is answered
`403 POLICY_DENIED` and no hook sees it, even if a hook would have rewritten
it. A call that passes then goes through the hooks: a hook's block is
`403 POLICY_DENIED` with `details.error_class = "ToolHookBlocked"`, a rewrite
is validated against the tool's schema and checked by the policy again before
the tool runs, and an `after_tool` replacement is what `result` returns. With
`dry_run: true` the hooks' `before_tool` runs first, as in a turn, so `allowed`
reflects a hook's block. See
[Tool and request hooks](tools-and-sandbox.md#tool-and-request-hooks-python-api).

The endpoint denies by default: it runs only tools whose registration
declares them read-only (`read_file`, `list_dir`, `grep_search`, `web_search`,
`web_fetch`, `memory_search`, `sessions_list`, …). Every other tool — anything
that may write, send, spend or change state, every MCP tool, and anything
registered later without the read-only flag — answers `404`. On top of that, a
name floor holds even if a flag changes: shell, terminal and code execution,
file writes, deletes and moves (including `memory`, memory and skill writes,
document creation, `publish_artifact`, `env_set`, `http_request`),
session renames, `sessions_spawn`, `sessions_send`, `subagents`, `acp`,
`message`, `cron` and scheduler tools, `gateway`, `node`, `browser`,
`router_control`, the paid media generators (`image_generate`, `tts`,
`music_generate`, `song_generate`, `voice_clone`, `voice_convert`,
`dubbing_*`), and any `trade*`/`trading*` tool. Lift a single tool with
`[tools.invoke] allow = ["create_pdf_report"]` — in `agentos.toml` only: config
RPC writes refuse to add an entry, and a connection the gateway recognizes as an
agent's cannot touch the setting at all. Tools run sandboxed in an unattended
context; an agent's connection (an agent token or an open exec window) is
refused with `403`.

## OpenAI-compatible endpoints

Any OpenAI client — the OpenAI SDKs, Open WebUI, an editor's "custom OpenAI
endpoint" — can drive an AgentOS agent through `GET /v1/models` and
`POST /v1/chat/completions`. They are **off by default**; turn them on in
`agentos.toml` and restart:

```toml
[gateway.http]
chat_completions = true
```

> **The gateway token gives full control of the gateway.** These endpoints
> take the same token as everything else: whoever holds it can run any
> agent's turns with that agent's tools (shell, files, memory, wallets as its
> policy permits), and from another machine it is a remote operator
> credential for the whole Control API, not just a chat key. Treat it like a
> root password. Do not paste it into a client or service you do not trust,
> and keep it out of client config files an agent can read (an editor's
> settings, `~/.continue/config.yaml`, an Open WebUI data directory): an
> agent whose shell reads the token can use it like you can. Give a client an
> API key instead (below).

**API keys.** A key opens `GET /v1/models` and `POST /v1/chat/completions`
and nothing else: not the RPCs, the WebSocket, the console or any other
route, where it is a wrong token like any other. Make one per client:

```sh
agentos gateway api-key laptop
```

The command prints the key once and writes nothing. It also prints the entry
to add to the gateway's config, which holds only the key's SHA-256:

```toml
[[gateway.http.api_keys]]
name = "laptop"
key_hash = "sha256:<64 hex digits>"
```

Then run `agentos config reload`; no restart is needed. To revoke a key,
remove its entry and reload again: its next request is refused, and a turn
already running finishes. Until the reload the edit is held and the old list
stays in force. The list is an owner-only setting, and config reads show each
hash as `[redacted]`.

By default a key reaches every agent. To limit it, name the agents:

```toml
[[gateway.http.api_keys]]
name = "laptop"
key_hash = "sha256:<64 hex digits>"
agents = ["researcher"]
```

`agentos gateway api-key laptop --agent researcher` prints the entry with that
line (repeat `--agent` for more). `GET /v1/models` then lists only those
agents, and any other agent answers the same `404 model_not_found` as one that
does not exist. `main` is the default agent, so `model: "agentos"` works only
with `"main"` in the list. An empty list or a malformed id is a config error;
an id no enabled agent has opens nothing. A gateway older than this setting
refuses to load a config that uses it.

The limit is on the agent a request names. It does not limit what that agent
does in its turn: its tools, the provider credentials it runs on, and the other
agents it may delegate to (`subagents.allow_agents`) stay as they are.

`rate_limit_per_minute = 10` in an entry (`--rate-limit 10`) caps the
`POST /v1/chat/completions` requests made with that key in any 60 seconds. One
more is `429` with `code: "rate_limit_exceeded"` and a `Retry-After` header,
before its body is read. A request that is then refused for another reason
counts too; `GET /v1/models` does not. Each key has its own count, kept in
memory. Unset, a key has only the limits every client has: `[rate_limit]` and
`max_concurrent_completions`.

By default a key can continue any session these endpoints created, whichever
client created it. `own_sessions = true` in an entry (`--own-sessions`) keeps
the key to the sessions it created itself:

- a session key of another client in `X-AgentOS-Session-Key` answers `400`
  (`code: "invalid_session_key"`), also when the gateway token or a key without
  the setting created it, or this key did before the setting was on;
- the same `user` value from another client is another session.

A key is known by its `name` here: a new key under the same name goes on with
the sessions of the old one. The setting limits this key, not the others: the
gateway token and keys without it can still continue its sessions, so set it on
every key you want apart. It does not separate what the agent itself keeps
between its sessions, such as its long-term memory and its workspace files;
give each client an agent of its own (`agents`) for that.

As with `agents`, a gateway older than `rate_limit_per_minute` or
`own_sessions` refuses to load a config that uses it.

A turn started with a key has the same limits as one started with the token,
so a key runs agents' turns with their tools and your provider credentials:
keep it as private as a password. Wrong keys count against the same lockout as wrong tokens
(`[auth.rate_limit]`), and a correct key does not clear that count. Keys work
with `auth.mode = "token"` only; the other modes ignore them.

Auth is the gateway's own (`Authorization: Bearer <token or API key>`); the
OpenAI SDKs send their `api_key` that way. With `auth.mode = "none"` the endpoints are
only allowed on a loopback bind with no `[gateway] public_origin`; any other
posture is refused at startup
([Configuration → OpenAI-compatible endpoints](configuration.md#openai-compatible-endpoints)).

```sh
curl -H "Authorization: Bearer $AGENTOS_TOKEN" http://127.0.0.1:18791/v1/models

curl -X POST -H "Authorization: Bearer $AGENTOS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"model": "agentos", "messages": [{"role": "user", "content": "Hello"}]}' \
  http://127.0.0.1:18791/v1/chat/completions
```

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:18791/v1", api_key=AGENTOS_API_KEY)
reply = client.chat.completions.create(
    model="agentos/researcher",
    messages=[{"role": "user", "content": "Summarise today's notes"}],
    user="alice",  # keeps a conversation per user
)
print(reply.choices[0].message.content)
```

**`model` is an agent, not a provider model.** `agentos` is the default
agent (`main`); `agentos/<agent_id>` is any other enabled agent.
`GET /v1/models` lists them. Anything else — a provider model name, an
unknown or disabled agent — is `404` with `code: "model_not_found"`. The
agent's own model and router settings decide which provider model answers,
unless the request names one.

**Choosing the provider model for one request.** Send
`X-AgentOS-Model: <model id>` to run this request's turn on that provider
model, ahead of the agent's own model and the Pilot Router:

```sh
curl -X POST -H "Authorization: Bearer $AGENTOS_TOKEN" \
  -H "Content-Type: application/json" \
  -H "X-AgentOS-Model: anthropic/claude-haiku-4.5" \
  -d '{"model": "agentos", "messages": [{"role": "user", "content": "Hello"}]}' \
  http://127.0.0.1:18791/v1/chat/completions
```

```python
reply = client.chat.completions.create(
    model="agentos",
    messages=[{"role": "user", "content": "Hello"}],
    extra_headers={"X-AgentOS-Model": "anthropic/claude-haiku-4.5"},
)
```

- The id must be one the gateway's provider (`llm.provider`) lists — the
  ids `agentos models list` shows, and the same check a model pinned from a
  chat goes through. The header cannot name another provider, endpoint or
  key. An id the provider does not list, or a list the gateway cannot read,
  is `400` with `code: "model_override_not_found"`; an empty value, one with
  spaces or control characters, or one over 200 characters is `400` with
  `code: "invalid_model_override"`. Either way nothing has started: no
  session is created, no turn runs, and a `stream: true` request gets the
  JSON error instead of an event stream.
- It applies to this request's turn only. Nothing is stored on the session,
  so the next request without the header runs on the agent's model again,
  and so do the turn's subagents and anything the gateway runs on the
  session after the request has ended.
- `model` in the response stays the agent you asked for (`agentos`,
  `agentos/<agent_id>`), with or without the header.
- It changes the model and nothing else: the turn has the same tools and
  the same limits (*What the turn may do* below).

By default, a client can request any model the provider lists, including
expensive ones. To limit this header, list exact model IDs in your config.

```toml
[gateway.http]
chat_completions = true
model_override_allowlist = ["anthropic/claude-haiku-4.5"]
```

Set `model_override_allowlist = []` to disable overrides. A disallowed ID
returns HTTP 403 (`model_override_denied`) before a session or stream starts.
An allowed ID still has to pass the provider check. This setting leaves
requests without the header and the agent's normal routing unchanged.

**Which session the turn runs in**, first match wins:

1. `X-AgentOS-Session-Key: agent:<agent_id>:openai-<name>` — a session this
   API keeps for that agent, created on first use. The header can only name
   such sessions: the key must start with the requested agent's
   `agent:<agent_id>:openai-`, `<name>` may hold only ASCII letters, digits,
   `.`, `_` and `-` (or be the `user:<hash>` of a key from point 2, sent back
   as the response gave it), and an existing session must be one this API
   created. Anything else — the operator's own chats, a console chat, an
   owner DM, a channel, a subagent or a cron session, another agent's
   session — is `400` (`code: "invalid_session_key"`), so an API request
   never writes into those transcripts, raises approval cards in them, or
   replaces their routing. The response echoes the key in
   `X-AgentOS-Session-Key`.
2. The OpenAI `user` field — `agent:<agent_id>:openai-user:<hash>`, where
   `<hash>` is an HMAC-SHA256 prefix of the value keyed with a secret this
   gateway creates on first use (`<state_dir>/openai-user-key`, mode 0600).
   The raw value is never part of a key, and without the secret nobody can
   check a guessed email or account id against a key seen in a log or the
   session list. The file is on the sandbox's sensitive-path floor whenever it
   exists, even with these endpoints off. That floor is best-effort: it stops
   an agent's file tools and plain shell commands that name the file, but not
   a command that builds the name indirectly. No permission mode opens it;
   `AGENTOS_SENSITIVE_PATHS_DISABLED` turns it off. A warning is logged when
   the file is read with a mode that lets anyone else read it. A file that is cut
   short is never silently replaced: requests with `user` get `503` until you
   fix or delete it. Every client sending the same `user` shares that session
   (a key with `own_sessions` has its own);
   deleting the file starts every `user` afresh. Echoed in
   `X-AgentOS-Session-Key`.
3. Neither — a throwaway session, deleted (with its task records) once the
   request ends, so it does not stay in the session list. That holds on
   every path: the answer, an error, the timeout, the client disconnecting
   (its turn is cancelled), the request being cancelled, and a failed
   delete (logged, retried every 30 s). If the gateway stops mid-turn, the
   turn is not resumed and the next startup removes the session. Only keys
   of the exact throwaway shape (`agent:<agent_id>:openai:<32 hex>`) this API
   created are ever removed this way: a session you named with the header is
   never swept, whatever its name contains.

   **What outlives it.** A throwaway turn cannot write long-term memory (the
   `memory` write tools are not offered, and automatic memory capture is
   off, also for its subagents and for a turn a finished subagent or
   background command wakes on the session), schedules no cron job (no API
   turn does, see below), and its subagents and the background processes it
   started end with it. What its tools did outside the session stays: files
   written in the workspace, commands run, messages sent, anything changed
   through another service.

**History.** OpenAI clients resend the whole conversation on every request.
In a session that keeps its own history (1 and 2 above) only the trailing
user message(s) after the last assistant message are sent to the agent; the
earlier ones are already in the session. A throwaway session gets the
earlier messages folded into one user turn as a transcript block. `system`
and `developer` messages become an instruction block at the top of this
turn's user message, for this turn only: they are never written to the
agent's configuration. Message content is text (a string, or `text` parts);
other part types (images, audio) are `400`. Requests on one session run one after another, like any
other message to that session.

**What the turn may do.** A turn started here is never the operator's,
whatever the request presents (the desktop's operator secret included). It
runs in the API's own route (source and caller kind `api`, never the
console's `web`), records `api` as who asked, and is restricted. The same
limits hold for everything the turn leads to: its subagents (and theirs),
and a turn the gateway runs on the session later, after the request has
ended — a subagent or background command reporting back. Such a turn runs in
the API's route too, unattended, and also records `api` as who asked.

- **Host commands** run without elevation. One that needs an approval (a
  warned command, one the sandbox level gates, a patch outside the
  workspace, a flow over its cost limit) is refused at once ("requires human
  approval"): nobody in the HTTP request can approve it, the turn cannot
  approve it itself (an `approval_id` it passes is not accepted), and the
  request never waits on a prompt in the console. The agent answers
  without running it.
- **Background processes**: the `process` tool sees only the processes this
  turn's session started, never the operator's or another session's.
- **Other sessions**: `sessions_send`, `sessions_history`, `sessions_list`
  and the other session tools reach only the turn's own session and the
  sessions it spawned, whatever `[session_access]` says — never the
  operator's chats, an owner DM, a channel or another agent's sessions.
  `session_search` and the transcript hits of
  `memory_search(source="sessions")` (or `"all"`) are held to the same
  sessions. So is a turn its shell starts with the `agentos` CLI: a message
  sent from there, or a goal set there, runs under the API turn's limits.
- **Subagents** of another agent only where the agent's own
  `subagents.allow_agents` names it; every subagent keeps the same ceiling.
- **No cron jobs, ACP harnesses, gateway control or node commands.** The
  `cron`, `acp`, `gateway` and `node` tools are not offered, and `sessions_spawn(runtime="acp")` is
  refused, whatever `[acp]` says. A cron job would run later outside these
  limits (in the operator's main session, delivering to the operator's
  channels), a harness runs on the host with its own shell and file tools, and
  the `gateway` tool could restart the gateway (when
  `[gateway_control] chat_restart` is on) or read configuration with
  `config_get`. Existing jobs cannot be listed, cloned, run or changed from
  here. `agentos cron add` and `cron update` from the turn's own shell are
  refused too.
- **Artifacts** are delivered without local paths in the reply.
- **No skill changes.** `skill_create`, `skill_edit`, `skill_delete`,
  `skill_install_community` and `install_skill_deps` are not offered: skills
  are shared by every agent and their instructions reach your own later turns,
  and the last one installs packages on the host. `skill_list`, `skill_view`
  and `skill_search_community` still work.
- Approvals, setup and config changes, and trades still wait for you in the
  console or the desktop app, as they do for an agent. The turn runs
  unattended, like a cron job: `ask_user`, `agents_list`,
  `subagents` and the channel `message` tool are not offered.

**Agents are refused.** A caller the gateway recognizes as an agent gets
`403` (`code: "agent_caller"`), as on `POST /tools/invoke` and
`/api/elevated-mode`: one presenting an agent token, a process the gateway
spawned (an agent's own shell; Linux only), and any local caller that proves
nothing stronger **while an agent's shell is running** (the exec window). So
your own OpenAI client on the same machine can get `403 agent_caller` while
an agent runs a command; retry with backoff once it finishes. **macOS and
Windows have no peer-process check**: there, an agent's shell is told apart
only through the exec window (open while an agent command or background
process runs), and a process an agent detached so it outlives its command
(`nohup … &`) is not recognized at all, on Linux too. The gateway
token is then the only line, which is why it must not sit where an agent can
read it.

**Client functions.** Supply `tools` to replace the agent's local tools for
one request. The client decides whether to execute each call. Validate the
name and arguments first, even for a function with the same name as a local tool.

```json
{
  "model": "agentos",
  "messages": [{"role": "user", "content": "Look up order 42."}],
  "tools": [{"type": "function", "function": {
    "name": "lookup_order",
    "parameters": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}
  }}],
  "tool_choice": "required"
}
```

Up to 128 unique functions are accepted. A function's `description`,
`parameters` and `strict` may be omitted or set to `null`. The object schema supports
`properties`, `required`, `additionalProperties`, `title`, `description`, `$schema`,
`$defs` and `$ref`. An empty list with no choice or `auto` keeps the agent's
own tools. Set `parallel_tool_calls` to `false` to allow at most one call.
Malformed arguments or extra calls in single-call mode fail the turn.
Choose `auto` (default),
`none` (no tools), `required` (at least one call), or a single function
with `{"type":"function","function":{"name":"lookup_order"}}`. A provider
that ignores a required choice fails the turn.

A call ends the reply with `finish_reason` set to `tool_calls`. CLI providers
close the process for that turn without waiting for a result. Append the
returned assistant message and one `{"role":"tool","tool_call_id":"<id>","content":"..."}`
per call to the next request. Results enter the user message as caller-supplied
text. Resend `tools` to allow more calls. Legacy `functions` and `function_call`
use a single call and a `function` reply with the matching `name`.

**Streaming.** Set `stream` to `true` to receive server-sent events
(`text/event-stream`). Each `data:` frame carries a `chat.completion.chunk`.
The first sets the assistant role, then `delta.content` carries display text.
A text answer ends with `finish_reason` set to `stop`. Completed calls arrive
in an indexed `delta.tool_calls` array before the `tool_calls` finish chunk
(or `delta.function_call` and `function_call` for legacy requests). To receive usage
in a final chunk with empty `choices`, set `stream_options.include_usage`
to `true`. The stream ends with `data: [DONE]`. Validation and admission
errors use HTTP status codes. Once streaming starts, a failed turn sends an
`error` frame in place of the stop chunk. A slow reader that falls more than
262,144 characters behind receives `stream_overflow` and the turn is cancelled.

The default response is a `chat.completion` object with `usage` (`prompt_tokens`,
`completion_tokens`, `total_tokens`, plus `cached_tokens` /
`reasoning_tokens` details when the provider reported them). A request waits
up to 15 minutes for the agent; past that its turn is cancelled and the
answer is `504`. A client that disconnects first cancels the turn too, in
every kind of session. A turn the gateway was running when it stopped is not
resumed at the next start (nobody is waiting for its answer); a session that
keeps its history keeps what the turn wrote up to then.

Errors use OpenAI's shape, `{"error": {"message", "type", "param", "code"}}`,
with credentials and local paths removed from `message`:

| Status | `code` | Meaning |
| --- | --- | --- |
| `400` | `unsupported_parameter` | A parameter this API cannot honour (`n > 1`, JSON `response_format`, `logprobs`, …) or one of the wrong type (*Parameters* below). |
| `400` | `invalid_session_key`, `unsupported_content`, … | A bad body, header or message. |
| `401` | — | Missing or wrong token or API key (the gateway's own `{"error", "code"}` body). |
| `403` | `agent_caller` | The caller is an agent (above). |
| `404` | `model_not_found` | `model` names no enabled agent. |
| `408` | `request_timeout` | The body did not arrive within `read_timeout_s` (60 s). |
| `413` | `request_too_large` | The body is over `[gateway.http] max_body_bytes` (4 MiB), declared or streamed. |
| `429` | `rate_limit_exceeded` | More than `max_concurrent_completions` (8) completion requests in flight at once. A request counts once its body has arrived and parsed, not while it is still uploading; bodies being uploaded have a cap of their own of the same size (`429` past it too). Also an API key past its own `rate_limit_per_minute`, with `Retry-After`. |
| `429` | `queue_full` | The session's queue is full. The shared rate limit (`[rate_limit]`, by transport peer, never by `X-Forwarded-For` from an untrusted peer) answers `429` too, with the gateway's own body. |
| `500` | `turn_failed`, … | The agent's turn failed or was cancelled. |
| `504` | `timeout` | No answer within 15 minutes. |

**Parameters.** Parameters that change what the answer *is* are refused
with `400` (`code: "unsupported_parameter"`, `param` naming it), so a client
never takes one free-text answer for what it asked. A parameter in the table
below with a value of the wrong type is a `400` naming it too, even one that
is otherwise ignored: `"stream": "false"` is a string, not a boolean, and is not guessed at.
`null` is the same as leaving the parameter out.

| Parameter | What happens |
| --- | --- |
| `model`, `messages`, `user`, `stream`, `stream_options`, `tools`, `tool_choice`, `parallel_tool_calls`, `functions`, `function_call` | Used, as described above. `stream_options` needs `stream: true`. Unsupported function options are refused. |
| `n` | Only the number `1` (`true` is refused). |
| `response_format` | Only `{"type": "text"}`; JSON mode and JSON schema are refused. |
| `logprobs`, `top_logprobs` | Only `false` and `0`. |
| `modalities`, `audio` | Only `modalities: ["text"]`; audio output is refused. |
| `web_search_options` | Refused: the agent searches with its own tools when it decides to. |
| `temperature`, `top_p`, `presence_penalty`, `frequency_penalty` | Ignored; must be a number. |
| `max_tokens`, `max_completion_tokens`, `seed` | Ignored; must be an integer. |
| `stop` | Ignored; must be a string or a list of strings. |
| `logit_bias`, `metadata`, `prediction` | Ignored; must be an object. |
| `store` | Ignored; must be a boolean. |
| `reasoning_effort`, `verbosity`, `service_tier`, `prompt_cache_key`, `prompt_cache_retention`, `safety_identifier` | Ignored; must be a string. |
| Anything else | Ignored, whatever its value. |

The ignored ones tune sampling, length, cost or bookkeeping: OpenAI clients
send many of them by default, refusing them would break those clients, and the
agent's own model settings decide. So an answer can be longer than
`max_tokens` and can contain a `stop` sequence. Only the type is checked, not
the range. A name not in the table is ignored rather than refused because
clients and proxies add fields of their own (`top_k`, `chat_id`, …); check the
spelling when a parameter seems to have no effect.

The answer is whatever the agent's turn ended with; a provider error the turn
recovered from (a fallback model answered) does not make it fail.

**Browsers.** CORS follows the gateway's origin policy and is not widened for
these routes: a browser-based client on another origin is refused until you
add that origin to `control_ui.allowed_origins` (or `[gateway]
public_origin`). Server-side clients send no `Origin` and are unaffected.

**Not covered** (yet):

- Several choices (`n`), JSON mode, log-probabilities, and choosing
  sampling settings per request.
- Limits per API key: one agent only, its own sessions, or its own rate.

## Inbound webhooks

External automation can reach the agent without a chat channel. These routes
take their own bearer, `[hooks] token`, sent as `Authorization: Bearer <token>`
or `X-AgentOS-Hook-Token`; the gateway token is refused there. Without a hooks
token they answer `404`.

| Method | Path | Body | Effect |
| --- | --- | --- | --- |
| `POST` | `/api/v1/hooks/agent` | `{message, agent?, session_key?}` | Enqueues `message` as a user message in `agent:<agent>:hook:agent`, or in `session_key` when it is under `agent:<agent>:hook:`. |
| `POST` | `/api/v1/hooks/wake` | `{reason?}` | Asks the heartbeat to run now (`503` when there is none). |
| `POST` | `/api/v1/hooks/<name>` | any JSON | Delivers to the agent and session of `[hooks.routes.<name>]`, message rendered from its `template`. |

Delivery answers `202` with `sessionKey`. Per hook name: `429` past
`rate_limit_per_minute` (default 60, with `Retry-After`); an `idempotency_key`
in the body or an `Idempotency-Key` header replays the first answer for five
minutes (`duplicate: true`), and the same key with a different body is `409`
with `details.code = "REQUEST_CONFLICT"`; and `409` with `details.code =
"FANOUT_LIMIT"` once the hook has delivered into `max_sessions_per_hook`
(default 1) distinct sessions within the last hour. A malformed or wrong token
is `401`, never an error page. Wrong tokens (the gateway token presented here
included) count against `[auth.rate_limit]` like wrong gateway tokens, in a
budget of their own: past it the address gets `429` with
`details.code = "AUTH_RATE_LIMITED"` on the hooks, while the rest of the API
is unaffected. Errors have the same typed shape as above. See
[Configuration → Inbound webhooks](configuration.md#inbound-webhooks) and
[Scheduling → Automation](scheduling.md#automation-from-outside).

## Streaming (WebSocket)

For streaming turns and live events, connect to the WebSocket route:

```text
ws://127.0.0.1:18791/ws
```

The WebSocket carries the same JSON-RPC methods the HTTP endpoints dispatch to,
plus server-pushed events. It is one route on the same app — the REST surface
above sits alongside it. See [`mcp-server.md`](mcp-server.md) for a bridge that
uses this transport.

### Handshake

1. The server sends `connect.challenge` with `{nonce, ts}` (`ts` in ms since
   the epoch).
2. The client answers with a `req` whose `method` is `connect` and whose
   `params` are `{minProtocol, maxProtocol, clientKind, client, auth?}`. The
   current protocol is `3`; send `minProtocol = maxProtocol = 3`. `client` is
   informational, `{id, version, platform, mode}`, every field optional.
   `auth.token` carries the gateway token.
   While the gateway is still booting, `connect` is answered with a retryable
   `UNAVAILABLE` (`details.code: "STARTUP_SIDECARS"`, `retry_after_ms`) and the
   socket closes `1013`; retry after `retry_after_ms`.
3. The server answers with a bare `hello-ok` frame (not a `res`) carrying
   `features.methods`, `features.events`, `features.capabilities` (additive
   feature names such as `typed-errors`, `challenge-ts`, `auth-rate-limit`,
   `rpc-http`, `supervisor-contract`; treat an unknown one as absent), `policy` and
   `auth.nonce` (the challenge nonce, so a client can check it answered its
   own challenge). `features.events` lists every event name the gateway may
   send (a connection that may only pair gets none); the same list is
   exported in `src/agentos/gateway/contract/schema/_events.json`.

Messages before `hello-ok` are capped at 64 KiB: a larger one (plain,
fragmented or compressed) closes the socket with `1009` before it is read.
After it the cap is `policy.max_payload` (25 MiB). One address may hold at
most 128 sockets in the handshake; the next upgrade is refused with HTTP 403. Malformed
frames answer `INVALID_REQUEST` with `details.code` `INVALID_FRAME` or
`INVALID_CONNECT_PARAMS` and an `errors` list. A protocol range the server
cannot meet answers `INVALID_REQUEST` with `details {code:
"PROTOCOL_MISMATCH", client_min, client_max, server_min, server_max,
reload_required}`; `reload_required` is true when the client is the older
side (a stale web console bundle).

### Errors

`error.code` is one of `INVALID_REQUEST`, `UNAUTHORIZED`, `FORBIDDEN`,
`NOT_FOUND`, `METHOD_NOT_FOUND`, `UNAVAILABLE`, `RATE_LIMITED`,
`INTERNAL_ERROR`, a long-standing code kept for existing clients
(`QUEUE_FULL`, `GATEWAY_RESTARTING`, ...), or a namespaced domain code
(`trading.operator_required`). The specific reason of a
new error is in `details.code` (`PROTOCOL_MISMATCH`, `AUTH_RATE_LIMITED`,
`REQUEST_START_TIMEOUT`, `QUEUE_FULL`, ...). `retryable: true` says trying
again later can succeed.

### Concurrency and backpressure

Up to four requests per connection run at once. Requests naming the same
session (`sessionKey`, or `key` on `sessions.*`) run in order, and a request
naming no session waits for every earlier one, so a client can still rely on
`chat.send` before `sessions.abort` or `subscribe` before a history read.
Session-less reads (`sessions.list`, `status`, `config.get`, `models.list`,
`usage.*`, ...) wait only for earlier session-less writes, so a poll is not
held back by another session's slow history. A request that cannot start
within 30 seconds answers `UNAVAILABLE` with
`details.code = "REQUEST_START_TIMEOUT"` (retryable).

Event frames carry a per-connection `seq`. When more than
`policy.max_buffered_bytes` (50 MiB) is waiting for a client that is not
reading, periodic refreshes (`tick`, `presence`, `health`) are dropped and
their `seq` still consumed, so the client sees a gap and resynchronizes;
anything else closes the socket with `1008` `slow consumer`.

`channel.status` `{name, state}` says that a messaging channel's state
changed. `state` is one of the `state` values of `channels.status`
(`connected`, `disconnected`, `retrying`, `start_failed`, `stuck`, `stopped`,
`terminal`, `blocked`); a channel waiting for its next automatic restart is
sent as `retrying`. The event carries no reason: read `channels.status` for the
rest. It goes to Control connections only (not to one opened with an agent's
token), once per change and not once per retry. Slack in Socket Mode, Discord,
email and Telegram with polling also report a connection that drops or returns
by itself: the first change is sent at once, and further ones within 5 seconds
are sent as one. A Discord channel counts as disconnected when a reconnect
attempt has failed, a Telegram one when its polls have failed for 30 seconds,
until one succeeds. For the other channels, and for a plugin's channel that does
not report it, such a change is noticed at the next `channels.status` read or
health sweep.

`sessions.list` returns `count` (rows returned) and `total` (all sessions before the limit).
`sessions.list` also takes an optional `agentId` (alias `agent_id`, a non-empty string; `default` means `main`): only that agent's sessions, newest first, filtered before `limit`, with `total` counting that agent only and `includePinned` adding only that agent's pins. Without it nothing changes; a non-string or empty value, one without a letter, digit or `_` (`!!!`), and an `agentId` and `agent_id` that name different agents are `INVALID_REQUEST`. A gateway older than this ignores the param and returns every agent's rows, so a client should still check each row's `agentId`.
`sessions.patch` and `sessions.rename` on an ephemeral WebChat key
(`agent:<id>:webchat:<suffix>`) that has no row yet create it first — the WebUI
mints that key client-side and only sends it on the first message; every other
key shape still fails with `NOT_FOUND`.

### Run lifecycle

`hello-ok.features.capabilities` names the behaviours below; check for a name
before relying on it.

- **`terminal-replay`** — every run ends with exactly one
  `session.event.done` or `session.event.error`, whichever path ends it (a
  normal end, a cancel, a crash, `sessions.abort`). The frame carries `state`
  (`done`, `error` or `aborted`) and `task_id`; an aborted one also carries
  `partial_text`. A run that failed always ends with `session.event.error`,
  even when it had already used tokens. A `done` frame also carries `outcome`
  (`{kind, reason, ...}`, with `kind` one of `completed`, `partial`,
  `budgetLimited`, `blocked`, `failed` or `interrupted`): the same record
  the task stores as `details.turn_outcome`. It is published after the task's terminal status is stored,
  before `task.<status>`. `task.*` and `sessions.changed` frames are kept in
  the session's replay buffer with a `stream_seq`, so
  `sessions.messages.subscribe {key, since_stream_seq}` replays them (with
  `meta.replayed: true`) to a client that reconnects late. Coding-agent and
  subagent child sessions get `sessions.changed` with their `run_status` too.
- **`inflight-snapshot`** — `sessions.messages.subscribe` and `chat.history`
  (unless paging with `before`) return `in_flight_run`: `null` when nothing
  runs (drop any live view), or `{run_id, task_id, status, started_at,
  through_stream_seq, text, text_truncated?, events?}` for the running
  turn. It is capped at 256 KiB, filled in that order of priority; text is cut
  from the front. `through_stream_seq` is the stream position it covers. A run
  whose terminal frame (`done` / `error` / `task.*`) was already sent is never
  reported, even while its task is being settled.
- **`sessions.questions {limit?}`** — the unanswered `ask_user` questions the
  most recently updated sessions end on (default 100 sessions, at most 500):
  `{questions: [{key, questions, toolUseId, askedAt}]}`.
- **`mid-turn-steering`** — a `chat.send` / `sessions.send` with an explicit
  `queueMode: "steer"` while the session's turn runs joins that turn instead
  of cancelling it (without `queueMode` the session's default still replaces
  the running turn, as before). The turn takes one
  waiting message per checkpoint: before starting the next call of an ordered
  tool sequence (calls not started get a "skipped" tool result), after a tool
  batch (the message follows the tool results), and when the model would end
  the turn (it continues instead). The user row is written when the turn
  takes the message; until then it is not in the transcript. A message no
  checkpoint takes runs as the next turn. When the running turn does not check
  (a coding-harness turn, a turn still starting) `steer` still replaces it.
  A `noMemoryCapture` message steers too; the turn it joins then skips
  memory capture, and so do the subagents and wakes it causes from then on. The send answer carries `task_id` and the effective
  `queue_mode` (`steer`, `interrupt`, `followup`, `collect`); an explicit
  `steer` that fell back to interrupt also carries `steer_fallback`:
  `attachments` (a message with attachments always starts its own turn) or
  `no_steerable_turn` (nothing running takes steering messages). `chat.history` (unless paging with
  `before`) returns `pending_inputs`: the session's queued messages, oldest
  first, as `{task_id, queue_mode, text, text_truncated?, queued_at,
  attachments, steer, message_id?}`; `message_id` is set when the user row is
  already in the transcript (a follow-up), so a client does not show it
  twice. `chat.abort {sessionKey, taskId}` (and `sessions.abort {key,
  taskId}`) withdraws a queued message — `{withdrawn: true, aborted: [],
  removed_message_id?}`, the task ends `cancelled` / `withdrawn` — stops just
  that run when it is the running one, and answers `delivered: true` when a
  running turn already took it. When a turn takes the message it emits
  `session.event.steering {text, message_id, task_id}` and adds a
  `{"type": "steer", "message_id"}` segment to its row's `tool_calls`.
  `chat.history` cuts such an assistant message at each `steer` segment and
  moves the steered user message between the parts (work before, message,
  work after); the last part keeps the row's ids, usage and artifacts, earlier
  parts get `<message_id>#partN` ids and `split_from`. While the turn runs,
  its part up to the newest steer is listed and `in_flight_run.text` holds
  only the text after it. A `delta_cursor` read whose turn would move a
  steered message the client already has answers `kind: "reset"`.
- **`idempotency-keys`** — `chat.send`, `sessions.send`, `sessions.create`,
  `cron.add`, `exec.approval.resolve` and `plugin.approval.resolve` accept an
  optional `idempotency_key`. The same key within five minutes returns the first
  answer; the same key with a different request fails with `INVALID_REQUEST`
  and `details.code: "REQUEST_CONFLICT"`. A `chat.send` / `sessions.send` key
  is also stored on the turn's task, so a retry after a gateway restart finds
  the turn instead of starting another.

`sessions.abort` stops the session's run and every child run it spawned
(coding-agent and subagent sessions, any depth), withdraws the approval
prompts they were waiting on, waits up to 10 s for them to end, and answers
`{aborted: [<run ids>], children_aborted: [<session keys>], key}`. If some are
still running after that, it fails with `UNAVAILABLE` and
`details: {code: "ABORT_INCOMPLETE", still_running: [...]}`. It waits in its
session's lane, so other sessions' requests on the same socket go ahead; the
runs it stops are the ones active when it started. A second `sessions.abort` /
`chat.abort` for the same session, sent on the same socket while the first is
still waiting, does not queue behind it: it starts at once, cancels the turn
without waiting out `turn_cancel_grace_seconds`, and both answer with the
stopped run ids. Requests sent after the stops still wait for both.

A stop that lands while the gateway is storing the turn's reply waits for
that write for up to five seconds (not at all after a second stop), and then
goes by what the store holds:

- The store has committed the reply, or has begun to: the reply stays in
  history and its usage is added to the session totals, even when the rest of
  the write finishes later. A run whose whole reply was produced ends
  `succeeded` / `completed`. The session's next turn starts once that write
  is over.
- Otherwise the reply is not kept, and its write is refused for good: it
  cannot appear in history later, behind a newer turn. The run ends
  `cancelled` with `error_class: "reply_not_saved"`. `task.cancelled` says so
  in `terminal_message`, and the run's `session.event.done` (`state:
  "aborted"`), when the gateway is the one to publish it, carries `code:
  "reply_not_saved"` and `terminal_message`, so a client that streamed the
  reply knows it will not be there after a reload.

A session's `stream_seq` keeps counting for as long as the session exists (a
follow-up turn on a finished child continues it); it restarts only with the
gateway, which a subscribe answer shows as a `current_stream_seq` below the
client's cursor or `replay_gap_reason: "cursor_ahead_of_stream"`.

A message another session sent (`sessions_send`, a follow-up to a coding
harness with no parent) is a `user` row with `provenance_kind:
"inter_session"`. Its row in `chat.history` also carries `provenance_envelope`,
the record the message travelled with: `{v, kind, message_kind, source_session_key,
source_agent_id, source_task_id, source_tool, target_session_key,
target_session_id, conversation_id, hop, in_reply_to, reply_to,
idempotency_key, delivery_mode}`. `v` is `1`; read the fields you know and
ignore a version you do not. Rows written before the envelope have
`provenance_kind` alone. `text` is the message as sent: the frame the model
reads it in (`<peer_message boundary=... from=...>`) is added only to the prompt. Only the
gateway writes this provenance: `sessions.send` and `chat.send` answer
`INVALID_REQUEST` to a client that sets the provenance kind `inter_session`, and
drop a `v` field from any provenance a client passes. When the
turn such a message starts begins, subscribers get `session.event.peer_message
{session_key, run_id, text, envelope, timestamp}`, since no client typed it.

`chat.history` answers stay under 6 MiB. A message over 128 KiB arrives as a
placeholder (`placeholder: true`, `byte_size`, `entry_id`, the tool calls'
identity, a short text preview); `chat.entry {sessionKey, entryId}` returns the
full row (over 20 MiB it answers `INVALID_REQUEST` with `PAYLOAD_TOO_LARGE`). `delta_cursor` (a `newest_cursor` from an earlier answer) returns only
the rows after it (`kind: "delta"`, at most 200 rows / 1 MiB, `has_more` when
there are more), or `kind: "reset"` with the latest page when the cursor no
longer names a row. Assistant text, in history and in `text_delta` frames, is
display-ready: reply directives, generated-artifact markers and leaked
tool-protocol text are removed by the gateway.

### Workspace files and the browser view (`workspace.files.*`, `browser.*`)

Control-surface only, and refused to a connection the gateway recognizes as
an agent's: an agent reads files and drives the browser through its own
tools, under their policy. WebSocket only (not in the HTTP allowlist).

| Method | Purpose |
| --- | --- |
| `workspace.files.list` | One directory of an agent's workspace (`path`, `agentId`). Hidden files, keys, credential files, databases and lock files are never listed; links are listed but never followed. |
| `workspace.files.read` | A text file's content, at most 1 MiB (`truncated` past that); `previewable: false` with a `reason` for binary data, images and PDFs. |
| `workspace.files.download` | A ticketed URL (see [Ticketed downloads](#ticketed-downloads)) for an image or a PDF, bound to this connection. |
| `workspace.files.resolve` | Map a path a tool call carried (relative, absolute inside the workspace, `~/…`, `/workspace/…`) to the relative form, lexically. A path under a `workspace` directory that exists elsewhere on the host (another agent's workspace) is `outside`, not an alias. `path: null` with a `reason` (`outside`, `denied`, `invalid_path`) when the browser cannot show it. |
| `browser.status` | Whether the browser tool is enabled and installed, its mode, and whether the session (`sessionKey`) has a browser running. Never runs the engine. |
| `browser.snapshot` | The running browser's tabs and a JPEG of the active tab (`image: false` skips it). `running: false` when there is none; `withheld: "private"` instead of an image for a page on a private address (managed mode). Neither starts a browser nor extends an idle one's TTL. |
| `browser.start` | Start the session's browser on `about:blank` (in attach mode, a new tab: the tab you are on is left alone). |
| `browser.navigate` | Open an `http(s)` URL (or `about:blank`) in the active tab, through the browser tool's allowlist and private-network check. |
| `browser.history` | `action`: `back`, `forward` or `reload`. |
| `browser.tabs.select` | Bring a listed tab (`tabId`: `t1`, `t2`, …) to the front. |

Refusals carry `details.code`: `workspace.*` (`denied`, `unsafe`,
`not_found`, `too_large`, `unsupported`, `invalid_path`) and `browser.*`
(`disabled`, `not_installed`, `attach_unconfirmed`, `not_running`,
`blocked`, `too_large`, `failed`).

### Sessions an agent's connection reaches

A Control connection the gateway recognises as an agent's (the hello's
`auth.operator.via` names how) reaches only its own session and the sessions
that session spawned directly, over the WebSocket and the HTTP routes alike.
Only an agent token this gateway minted names a session: an agent's shell,
`execute_code` and a scheduled script are handed one (`AGENTOS_AGENT_TOKEN`)
and the CLI presents it. Every other connection the gateway recognises as an
agent's names none, and so reaches no session: a process the gateway started
that presents no token of its own (`via: "process"`), a token this gateway
did not mint (one from before a restart), and any connection opened while an
agent command was running that proves nothing stronger (`via: "window"`,
your own CLI or loopback console included: reconnect when the command ends,
or use the desktop app or a paired device).

Even in an allowed session, a turn sent by an agent with `sessions.send`
or `chat.send` does not speak for the operator. Session tools apply the
configured access policy, and operator-only actions such as scheduling a
script require your own console. Use the agent's session or its direct
children for agent messages.

Every method that reads, subscribes to, stops or changes one session by its
key checks this: `sessions.get`, `sessions.resolve`,
`sessions.messages.subscribe`, `sessions.abort`, `sessions.patch`,
`sessions.rename`, `sessions.pin`, `sessions.reset`, `sessions.delete`,
`sessions.contextCompact`, `sessions.compact`, `sessions.truncate`,
`sessions.send`, `chat.send`, `chat.history`, `chat.entry`, `chat.thinking`,
`chat.suggestNext`, `chat.abort`, `chat.inject`, `goal.get`, `goal.command`,
`router.hold.*`, `acp.status`, `acp.cancel`, `acp.close`,
`artifacts.download` and the `?sessionKey=` download URLs,
`checkpoints.rollback`, and `usage.status` with a `sessionKey`. Anything else
answers `FORBIDDEN` with `details: {code: "session.read_forbidden"}` (a read)
or `"session.write_forbidden"` (a send, stop or change), `reason:
"agent_scope"`, the `key` asked for and the connection's own binding
(`agent: {via, sessionKey, agentId}`). A session it spawned is also subject
to [`[session_access]`](sessions.md#session-access): refused under
`visibility = "self"`, and sending to, stopping or changing one under
`control = "none"`, with `reason: "session_access"`.

Such a connection never starts a session by naming a key: a send
(`sessions.send`, `chat.send`, any `intent`) to a key with no session yet is
refused (`reason: "agent_scope"`), as is a rename or patch that would create
a draft, since that key may be the one a channel, a webhook, the `/v1` API or
you use next. `sessions.create`, whose key the gateway makes up, files the
new session under the connection's own (`spawned_by`) and for its own agent
only (`agentId` names that agent or is left out), so it can use it
afterwards: `agentos chat` run from an agent's shell chats in such a session.
When that session is deleted, the token stops naming it, on a connection
already open with it too: that connection then reaches no session and its
subscriptions to the key deliver nothing.

Lists hold the same sessions: `sessions.list`, `sessions.preview`,
`sessions.questions`, `status` (`active_sessions`), `usage.status` (its
totals are theirs), `approval.list`, `exec.approval.snapshot` and
`GET /api/approvals` (exec and plugin approval requests and remembered
answers of those sessions; one naming no session is left out; trading
approvals are not session-scoped and are not covered here), `memory.search`
(transcript hits of those sessions only; `memory.raw_fallbacks.*` is refused),
and `acp.sessions`,
whose rows also leave out where and as what a harness runs (`pid`, `cwd`,
`activity`, `last_error`, record ids). `sessions.subscribe` delivers the
lifecycle events of those sessions only, checked as each event is sent, and
the `approval.*` and `sessions.diff_notes.changed` broadcasts reach such a
connection only for its own session.

Cron jobs follow the agent and the sessions they reach. Such a connection
sees only its own agent's jobs. Of those, a job bound to a session or
mirroring its result into one is listed (`cron.list`, `GET /api/cron`), shown
and read (`cron.status`, `cron.runs`, `cron.runOutput`) when one of those is
a session it may read, and changed, run or removed (`cron.update`,
`cron.run`, `cron.remove`) only when it may change both. A job bound to no
session is listed, read and driven only when the session that created it is
the connection's own or one it spawned. Any other job answers as a missing
one. `cron.add` and `cron.update` naming a session need the right to change
it; `agentId` names the connection's own agent or is left out;
`sessionTarget: "main"` (and so `system_event` jobs) is refused; the text
passes the scheduled-prompt check. A job such a connection adds is filed
under its own session. `cron.subscribe` takes a `jobId` it may see; all jobs
(`cron:*`) are refused.

Memory is per agent: the `memory.*` methods from such a connection reach its
own agent's memory only (`agentId` names that agent or is left out; another
is refused with `memory.operator_required`).

Your own connections are not narrowed: the CLI and web console on this
machine, the desktop app, a paired device or browser passkey session, a
client holding the gateway token from another machine, and a chat channel
acting for its own chat.

### Session children and workspace changes

Read-only and Control-surface only (channels and nodes are refused).
WebSocket only (not in the HTTP allowlist). Fields are snake_case; times are
epoch milliseconds. A Control connection the gateway recognises as an agent's
(bound by the agent's token, its process or a tool-call window) reads only
its own session:
`sessions.children` of its own session, and `checkpoints.*` of its own session
or of a session it spawned. Anything else answers `FORBIDDEN` with
`details: {code: "session.read_forbidden", reason: "agent_scope"}`. A session
it spawned is also subject to [`[session_access]`](sessions.md): under
`visibility = "self"` it is refused with `reason: "session_access"`.
`sessions.children` of its own session is a read of its own session, so
`[session_access]` does not filter it: it lists every run that session
spawned in every visibility mode, `"self"` included. Your own CLI and console
read any session.

| Method | Purpose |
| --- | --- |
| `sessions.children` | The subagent and coding-agent runs one session spawned, oldest first (spawn order; it does not move while children run). Params: `key` (the parent), `limit` (default 100, at most 500), `offset`. Answer: `{key, children, count, total, offset, has_more, ts}`. Not limited by the `sessions.list` page. A child row carries `status_note` (`{phase, note, updated_at}`, the child's own `set_status`; absent when it set none) and, for a spawn that has attempts, `attempt_id`, `attempt` and `retry_of`. `sessions.list` rows carry `status_note` too (`null` when none). |
| `checkpoints.summary` | What the session changed in its workspaces since its first [checkpoint](tools-and-sandbox.md#file-checkpoints-and-rollback): `added`, `removed`, `files_changed`, `binary_files`, `files` (`path`, `old_path`, `status`, `added`, `removed`, `binary`, `root`, `root_label`, `display_path`, `lossy_path`), `files_truncated`, `baseline`, `roots` (each with a `label`), `computed_at`, `partial`. Params: `key`, `limit` (files listed, default 200, at most 1000; the totals count every file), `refresh`. |
| `checkpoints.diff` | Unified diff of one file of that summary (`path`, plus `root` when the path changed in several workspaces), or of the whole summary without `path`. `maxBytes` (default 256 KiB, at most 1 MiB) caps `text`; `truncated` says it was cut and `total_bytes` is the uncut size (`null` when not known). Also `root_label`. |

A child row is `{key, agent_id, agent_name, runtime, label, label_source,
status, task_status, task_id, terminal_reason, created_at, started_at,
ended_at, duration_ms, model, usage, spawn_depth, parent_task_id, lifecycle}` (plus
`acp_agent` for a coding agent). `agent_name` is the name `agents.list` shows,
`null` for an unknown agent. `status` is one of `queued`, `running`, `done`,
`failed` (also a timeout, an interrupted run or a status this gateway does not
know; `task_status` keeps the exact one) or `cancelled`. `started_at` is the
child's first task start, `ended_at` its latest turn's end, `null` until the
child ends; so a finished child's `duration_ms` (`ended_at` or now, minus
`started_at`; `null` before it starts) includes idle time between follow-up
turns. `label` is the
session's name, else the first line of its task, at most 80 characters
(`label_source`: `name`, `task`, `label` or `key`); the task prompt itself is
never sent. `usage` is `{input_tokens, output_tokens, total_tokens, cost_usd}`
or `null` before the child used any. An unknown parent answers `NOT_FOUND`
(`details.code: "session.not_found"`).

The change summary compares the session's oldest checkpoint of each workspace
with the workspace as it is now, through the checkpoint store's own shadow
repository (the workspace's `.git` is never read). It is net, not cumulative,
and includes edits anyone made to that workspace after the baseline. `status`
is `added`, `modified`, `deleted` or `renamed` (`old_path` set); a binary file
counts as changed with `added`/`removed` `null`. A summary is cached for 10 s
and recomputed sooner when the session takes a new checkpoint; `refresh: true`
skips the cache, but a workspace is staged again at most once every 2 s, and
sessions sharing a workspace share one staging. `root_label` is the
workspace directory's name (made unique with its parent's name), so a client
need not show host paths; `display_path` is `path`, prefixed with
`root_label/` when the summary spans several workspaces. A file name that is
not UTF-8 is sent with U+FFFD in place of the bad bytes and `lossy_path: true`;
`checkpoints.diff` accepts that form. `partial: true` means some workspaces
failed (listed in `errors`) and the totals cover the others. A whole diff
over several workspaces opens each part with a `# workspace: <root_label>`
line and stops at the first part the cap cuts. A diff is taken between the same two trees as the cached
summary, so it matches the list. When there is nothing to compare the answer
is still `ok`, with every key present, `available: false` and `reason`:
`no_checkpoints`, `disabled` (`[checkpoints] enabled = false`), `git_missing`
or `error` (with `message`). A `path` outside the list answers `NOT_FOUND`
(`details.code: "checkpoints.unknown_path"`); an absolute or `..` path is
`INVALID_REQUEST`.

A child's `sessions.changed` (`reason: task_running` / `task_terminal`) also
carries `parent_session_key`, so a client watching a parent can update its
child list without a lookup.

`sessions.changed` with `reason: "lifecycle"` says a session was closed,
archived or opened again (`lifecycle`: `closed` / `archived` / `open`), once
per change. It carries no `run_status`: `status` says how the latest run
ended, and a session can be closed without that changing (a finished
subagent that is then closed stays `done`). A child's frame carries
`parent_session_key` here too.

### The "needs you" inbox and diff notes (`activity.*`, `sessions.diff_notes.*`)

The operator's own view. A connection the gateway recognises as an agent's is
refused (`FORBIDDEN`, `activity.operator_required` /
`sessions.operator_required`). A paired device calls them with its connect
proof alone. A browser's passkey session calls all but one without a
signature: they read, or write only the operator's read marks, and answer or
run nothing. `sessions.diff_notes.set` it must sign, as it signs
`chat.inject`: **Send notes** puts the notes in the session as your own
message. Times are epoch milliseconds.

| Method | Purpose |
| --- | --- |
| `activity.inbox` | What waits on you, newest first. Params: `limit` (default 100, at most 200), `includeRead` (also list read items, `read: true`). Answer: `{items, needsYou, unread, truncated, now}`. Also over HTTP ([`POST /api/v1/rpc`](#rpc-over-http)). |
| `activity.mark_read` | Mark items read for every client and device: `ids` (at most 200) or `all: true`. `all` marks every unread item that came in up to `before` (epoch ms, default now; send the `now` of the inbox you showed), not only the ones a page lists. Answer: `{marked}`. An approval or a question waits for an answer and leaves the inbox when answered: naming one answers `activity.needs_input` (`details.ids`); `all` skips them. |
| `sessions.diff_notes.get` | Your line notes on a session's changes: `{sessionKey, notes, updatedAt}` (`updatedAt: 0` when there are none). |
| `sessions.diff_notes.set` | Replace a session's notes (at most 200). With `baseUpdatedAt` (the `updatedAt` you last read, `0` for none), a write by another client since then answers `sessions.diff_notes_conflict` (`details.updatedAt`, `details.notes`) and writes nothing; the check and the write are one step, so of two writers on the same base exactly one wins. A note's `path` takes no line breaks, other control characters or bidi controls (U+200E, U+200F, U+061C, U+202A-U+202E, U+2066-U+2069). Notes for one more session answer `sessions.diff_notes_full` once 1000 sessions hold notes. Other clients get `sessions.diff_notes.changed {sessionKey, updatedAt, by}`. Signed from a browser's passkey session. |

An inbox item is `{id, kind, state, needsInput, read, createdAt, sessionKey,
title, preview}` plus fields of its kind. `state` is `needs_you`, `done`,
`failed` or `idle` (a held-back run):

- `approval`: every pending approval, all namespaces (`approvalId`,
  `namespace`, `toolName`, `onceOnly`: allow once or deny only, `needsPerson`:
  no policy or mode switch answers it). `preview` is the command.
- `question`: an `ask_user` question a session ends on (`questionCount`).
- `child`: a subagent or coding-agent session that ended in the last 7 days
  (`parentKey`, `status`, `outcome`: `succeeded` / `failed`, `agentId`,
  `childKind`: `subagent` / `acp`). `preview` is the start of its last reply.
  A retried attempt is not listed (its retry is); a child that ends again
  after a follow-up is a new, unread item. How it ended is read as
  `sessions.children` reads it: its latest task row, else its session row
  (a cancelled child is `failed` here), so the inbox and the session tree
  agree; one whose task runs again is not listed until that ends.
- `cron`: a scheduled run in the last 7 days that failed, or that was held
  back for a used-up subscription window (`status: "deferred"`), with
  `jobId`, `runId` and `status`. `preview` is the error or the summary.

`title` and `preview` can be text an agent wrote: clients show them as data.
Read marks are kept in the gateway database for 30 days. When the inbox
changes (an approval queued or answered, a child ends, a run fails or is held
back, items marked read), Control connections get `activity.changed
{reasons}` (`approval`, `child`, `cron`, `read`) and read the inbox again; a
question arrives on its session's own frames.

A note is `{id, path, side, start, end, text, anchor, resolved, createdAt,
updatedAt?, sentAt?}`: `side` is `new` (line numbers of the changed file) or
`old` (a range of removed lines), `anchor` is `{lines, hunk?}`, the text of
the noted lines and the hunk's header, so a client can find the lines again
after the diff changes, and show the note as outdated when it cannot. `text`
is 1 to 4000 characters; unknown keys are dropped. Deleting a session deletes
its notes.

### Activity timeline (`activity.timeline`)

What happened, the latest first, built from what the gateway already stores
(the task ledger, transcript rows, child sessions, compaction records and the
approval queue); there is no event store of its own. The operator's own view:
a connection the gateway recognises as an agent's is refused
(`activity.operator_required`, with the binding in `details`), and one
session's view also goes through the session read check. A channel
connection is refused. A paired device and a browser's passkey session read
it without a signature. WebSocket only.

Params: `sessionKey` (one session; without it, every session), `kinds` (one
or more of `turn`, `tool`, `subagent`, `cron`, `compaction`, `error`,
`approval`; left out, every kind the view lists; an empty list is refused),
`limit` (default 100, at most 200; `null` is the default) and `before` (the
`nextCursor` of the previous page). Answer: `{events, nextCursor, truncated,
now}`.

An event is `{id, ts, kind, sessionKey, title, state, ref}`; `ts` and `now`
are epoch milliseconds, `state` is `queued`, `running`, `done`, `failed`,
`cancelled`, `needs_you` or `unknown`:

- `turn` / `cron`: a turn's start and, once it ended, its end (`ref.phase`
  `start` / `end`, `ref.taskId`, `ref.runKind`, `ref.durationMs`); `cron` for
  a turn a schedule started. A turn that never started is one event,
  `ref.phase: "queued"`. A message steered into a running turn is part of
  that turn and is not listed. Across sessions, one event per turn at its
  last change.
- `error`: a turn that failed; `title` is its exception class.
- `tool` (one session only): a tool call and whether it worked. It is
  `running` only in the in-progress row of the turn that runs now; a call
  with no result in any other row is `unknown`. `title` is the name the model
  called, only when it is an identifier and a tool this gateway registered;
  otherwise `null`, with `ref.unnamed` saying why: `acp` (a coding-agent
  session, or a session whose row is missing), `not_identifier` or
  `unregistered`.
- `subagent`: a session this one spawned (`ref.childSessionKey`,
  `ref.childKind`: `subagent` / `acp`, `ref.agentId`; `state` from the child
  session's row); across sessions, a child's run.
- `compaction` (one session only): `ref.removed`, `ref.kept`,
  `ref.tokensBefore`, `ref.tokensAfter`; `title` is the trigger.
- `approval`: a pending approval (`ref.approvalId`, `ref.namespace`); `title`
  is the tool's name under the same rule as `tool`, and never for a
  coding-agent namespace (`acp`, `acp_*`). Pending approvals come first,
  before every other event and whatever their time, in both views; the rest
  follow, the latest first.

No event carries a tool's arguments or result, a command, a path, a message,
an error message, or a session or job name. Every read walks an existing index
from where the previous page stopped and stops after a number of rows that
follows `limit`, so a page costs the same however long the history is.
Pending approvals are the exception: they are read as `approval.list` reads
them (every unanswered prompt; the queue expires them), at most 200 of the
view's own per page.

`nextCursor` is opaque: pass it back unchanged with the same `sessionKey` and
`kinds`; a cursor the method did not write is refused (`INVALID_REQUEST`). It
holds each source's index position, including a source the page read but
showed nothing of, so a row written after a page was read does not show up on
the pages after it (it shows on a new first page). A compaction moves rows
between the live and the archived transcript: one that happens while a client
pages can leave the older pages out of order or short until the client reads
them again from the top. When a source walked its read budget (3 reads of
`limit + 1` rows) without an event of the chosen kinds, the page still lists
other sources' events newer than the last row that source read, then stops
with `truncated: true` and a cursor; `nextCursor` is `null` when there is
nothing older. Answered approvals and scheduled runs that failed before a
turn started are not listed.

### Running work (`tasks.active`, `tasks.changed`)

The Task Manager's read: the work queued and running in every session, and
what ended last. The operator's own view: a connection the gateway recognises
as an agent's (an agent token, an agent's process, or one that connected
while an agent's shell ran) is refused (`FORBIDDEN`,
`tasks.operator_required`, `details` naming that binding). Control
connections only (not over HTTP), including a paired device and a browser's
passkey session. Times are epoch milliseconds.

| Param | Meaning |
| --- | --- |
| `includeLive` | List the queued and running tasks (default `true`), oldest first. |
| `includeRecent` | Also list the tasks that finished last, the latest first. |
| `recentLimit` | How many finished tasks: 1 to 200, default 50. |
| `kinds` | Only these kinds: `main`, `channel`, `subagent`, `acp`, `cron`, `heartbeat`, `memory`. Without it every kind but `heartbeat` and `memory`. `heartbeat` and `memory` rows appear only for such runs queued through the task runtime; heartbeats and memory reviews run outside it today, so none are listed. |

Answer: `{tasks, now}` (`now` is the gateway's clock). A row is `{taskId,
sessionKey, agentId, kind, status, queuedAt, startedAt, finishedAt,
parentSessionKey, title, currentTool, toolStartedAt, acpActivity?, usage,
cancel}`:

- `status`: `queued`, `running`, or how it ended (`succeeded`, `failed`,
  `cancelled`, `timeout`, `abandoned`, `blocked`). `blocked` is a turn a
  request hook refused (`terminal_reason: request_vetoed`): neither done nor
  broken. A client that does not know a status should show it as ended.
- `kind`: any run in a coding-agent session is `acp`.
- `currentTool`: the tool a running turn is in, as the tool's identifier
  (`exec_command`), with `toolStartedAt`; `null` between tools. Never set on
  an `acp` row: a harness names its steps with free-text labels.
- `acpActivity` (`acp` rows): `{kind, toolCalls, turnElapsedS, live,
  agentName}`, where `kind` is the ACP step kind (`read`, `edit`, `execute`,
  `think`, `text`, `other`, ...). No command, file name, process id or
  working directory.
- `usage`: `{totalTokens, costUsd}`, the session's totals, which move when one
  of its turns ends.
- `cancel`: the existing method that stops it: `session` (`sessions.abort`
  with `taskId`; a queued task is only taken out of the queue, a running one
  stops with every running subagent and coding agent under its session),
  `acp` (`acp.cancel`), or `null` once it ended.

Finished rows are ordered by when they ended, read one end status at a time
along an index and stopping at `recentLimit` rows each. Without `main` and
`acp` in `kinds`, the read takes only the run kinds asked for. With `acp` but
not `main`, any turn typed into a session may be a coding agent's (that is
decided by its session), so turns are read and the ones that are not
coding-agent turns are dropped after the read: such a call can return fewer
than `recentLimit` rows while older matching ones exist. There is no paging.

When work is queued, starts, ends, or a running turn enters or leaves a tool,
Control connections get one `tasks.changed {reasons}` per burst (250 ms):
`reasons` is a sorted subset of `queued`, `running`, `finished`, `tool`, and
nothing else (no session, task, agent or tool name). A connection that
presented an agent token is not sent it. Clients read `tasks.active` again;
`tool` alone changes only the live rows.

### GitHub work (`work.*`, `work.changed`)

What [GitHub work](github-work.md) read, decided and answered. Control
connections only (not over HTTP), including a paired device and a browser's
passkey session. Times are epoch milliseconds.

| Method | Params | Answer |
| --- | --- | --- |
| `work.status` | none | `{state, reason, repo, agentId, acceptMode, accountLogin, lastOkAt, lastError, failures, nextPollAt, change}`. `state` is `off`, `blocked` (see `reason`), `held` (safe mode), `failing` or `ready`. `change` is `{state, reason}` for changes of the code: `off` (`disabled`, the default), `blocked` (see [the reasons](github-work.md#when-no-change-is-made)) or `ready`. |
| `work.tickets` | `limit` (1 to 100, default 50), `cursor`, `stage` | `{tickets, nextCursor}`, newest first. `stage` keeps one stage (`queued`, `running`, `replying`, `answered`, `needs_you`, `stopped`; anything else is `INVALID_PARAMS`), and a cursor belongs to the `stage` it was read with. A ticket is `{ticketId, repo, number, isPull, title, url, stage, stageReason, openedBy, agentId, sessionKey, attempt, replyUrl, change, createdAt, updatedAt, endedAt}`. `sessionKey` is the session of the latest run, `null` before the first. `change` is `{attempt, state}` of the latest change of the code, `null` without one. |
| `work.events` | `limit`, `cursor`, `ticketId` | `{events, nextCursor}`: comments that were decided, newest first, each with its `decision` and `reason`. |
| `work.stop` | `ticketId` | `{ticket, stopped}`. `stopped` is `false` when the ticket had ended before. |

The three reads refuse a connection the gateway recognises as an agent's
(`work.operator_required`). `work.stop` also refuses one that proves nothing
(`unbound`): only the owner stops a ticket. When something changes, Control
connections get one `work.changed {reasons}` per burst (250 ms), except those
opened with an agent's token: `reasons` is a sorted subset of `source`,
`events`, `tickets` and `changes`, and nothing else. `source` stands for
`work.status`, `changes` for `work.change.get`. A
read that finds nothing sends none, so `lastOkAt` and `nextPollAt` move on
without one; nor does a `[work]` that is switched on while it is off, because
nothing of it runs before the restart. `lastOkAt` is the last read of `repo`:
`null` until a newly configured repository was read once.

#### Changes of the code (`work.change.*`)

What the agent wrote when somebody asked for
[a change of the code](github-work.md#changing-code), and your decision on it. While
changes are held or switched off, the two methods that would start something answer
`work.change_held`. The others work: a change that is there can be read and
discarded. They are Control connections' only, like those above.

| Method | Params | Answer |
| --- | --- | --- |
| `work.change.get` | `ticketId`, `attempt` (default: the latest) | `{change}`, `null` when the ticket has none. `change` has its `state` (`writing`, `ready`, `approved`, `published`, `discarded`, `superseded`, `failed`), the commits, the texts that would become public, `files`, `checks` and, while it is `ready`, the `approvalDigest`. `pushedAt` is when its commit became public in the agent account's fork; it stays set whatever becomes of the change. While it is `null` and `approvedAt` (the last approval) is set, the commit may be public already; without either, nothing of it is. `pull` is the draft pull request: the one a new version goes into, the one it was published as, or one that was found after the version was over, which may be closed by then. While it is `null` and `approvedAt` is set, a draft may be open on GitHub all the same. |
| `work.change.diff` | `ticketId`, `attempt`, `path` (one of `files`) | `{path, oldPath, text, totalBytes}`: the changed lines of one file, never cut. A byte that is not UTF-8 is shown as `⟦FF⟧`, with its own value. |
| `work.change.approve` | `ticketId`, `attempt`, `commit`, `approvalDigest` | `{change, ticket, approved}`. Fits exactly the change that was read: if a text, the commit or the check result differs, it is refused. The gateway publishes it afterwards, by itself: `state` becomes `published`, or `ready` again with the reason in `stateReason` when it cannot be. |
| `work.change.revise` | `ticketId`, `attempt`, `note` (1 to 4,000 characters) | `{ticket}`. Asks for another version of the ticket's latest change, while the ticket waits: one that is `ready` or `failed`, or `superseded` by a request that came to nothing. |
| `work.change.discard` | `ticketId`, `attempt` | `{change, ticket, discarded}`. Nothing more of the change is published; a commit that was pushed stays in the fork. |

`approved` and `discarded` are `false` when that was decided before. The two
reads refuse an agent's connection. The three decisions also refuse one that
proves nothing, a paired device signs `approve`, and a browser's passkey session
signs `approve` and `revise`. Errors: `work.not_found`,
`work.operator_required`, `work.change_terms_changed`, `work.change_not_ready`
(`details.state`) and, from `approve` and `revise`, `work.change_held`
(`details.reason`: a reason of `work.status`, or `repository_changed` when the
config names another repository than the ticket's). `work.change.diff` answers
`UNAVAILABLE` when the lines of a file that is part of the change cannot be read.
With `details.reason` `not_kept` they never will be again: the lines of a version
that was discarded or replaced are kept for 30 days from that moment. They go only
once GitHub has dated a comment after that too, so a gateway whose clock is ahead
deletes nothing by itself. These are never deleted: a version that was approved
once, also when no push of it is on record, because it may be public, and one the
next version of an open ticket starts from.

### Environment variables (`env.*`)

Control-surface only. Values never appear in a listing.

| Method | Purpose |
| --- | --- |
| `env.list` | Every known variable: name, set/unset, source, description, owner, and a **masked** value. |
| `env.set` | Write one variable. Returns its new state without echoing the value. |
| `env.unset` | Remove one variable from `~/.agentos/.env`. |
| `env.reveal` | Return one real value. Rate limited to 5 per 30s and written to the audit log. |

Writes are refused for names that steer subprocess execution or AgentOS runtime
posture; see
[configuration.md](configuration.md#what-cannot-be-written-through-agentos).
`env.set` and `env.unset` report `restartRequired` per variable — provider
clients are built at boot with the key they had then, while other variables are
picked up by the next process AgentOS spawns.

## Example

On the default loopback bind these work as-is, no token needed:

```sh
# Liveness
curl http://127.0.0.1:18791/health

# System status
curl http://127.0.0.1:18791/api/system/status

# Send a chat turn (message is required; sessionKey is optional)
curl -X POST \
  -H "Content-Type: application/json" \
  -d '{"sessionKey": "agent:main:webchat:default", "message": "hello"}' \
  http://127.0.0.1:18791/api/chat
```

When the gateway runs with `auth.mode = "token"` (any public bind), add the
token to each `/api/*` call:

```sh
curl -H "Authorization: Bearer $AGENTOS_TOKEN" \
  https://gateway.example.com/api/system/status
```

## Source

The full route table is defined in `create_gateway_app`:
[`src/agentos/gateway/app.py`](https://github.com/use-agent-os/agent-os/blob/main/src/agentos/gateway/app.py) (the `routes`
list). File-and-media routes are registered just below it via
`register_upload_routes`, `register_attachment_routes`,
`register_artifact_routes`, `register_download_routes` and
`register_audio_transcription_routes`; then `register_inbound_hook_routes`
and `register_tools_invoke_route`.

Read next:

- [`gateway.md`](gateway.md)
- [`mcp-server.md`](mcp-server.md)
- [`web-ui.md`](web-ui.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
