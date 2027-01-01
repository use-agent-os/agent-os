---
name: agentos
description: "Operate and configure AgentOS itself: the `agentos` CLI, agentos.toml, gateway/Web UI, providers and models, web search, X (Twitter) search via xAI (`x_search`; SuperGrok login or XAI_API_KEY), skills, channels, sessions, ACP coding harnesses (Claude Code, Codex, Gemini CLI, ... driven over the Agent Client Protocol), cron, sandbox, and memory. Use when: (1) the user asks to change an AgentOS setting or turn a capability on (model, provider, router tier, auth/login, channels, search), (2) starting, stopping, or debugging the gateway or Web UI, (3) installing, updating, or removing skills and taps, (4) inspecting sessions, usage/cost, cron jobs, or diagnostics, (5) migrating from another agent runtime. NOT for: authoring new skills (see docs/features/skills.md), delegating a coding task to Claude Code / Codex / another harness (use the sub-agent skill), or modifying AgentOS source code."
always: false
triggers:
  - agentos
  - config.toml
  - agentos.toml
  - gateway
  - provider
  - "change model"
  - "install skill"
  - onboard
  - doctor
  - x search
  - x_search
  - twitter
  - xai
  - supergrok
provenance:
  origin: agentos-original
  license: MIT
metadata:
  agentos:
    emoji: "🧭"
---

# AgentOS self-operation

AgentOS is the agent runtime you are (or may be) running inside: a Python
framework (`pip install use-agent-os`) with a Typer CLI (`agentos`), a local
gateway server with a Web UI, messaging channels, a skills system, memory,
cron, and a model router. This skill teaches you to configure and operate
AgentOS on the user's behalf through its CLI and config file.

Docs: local `docs/` in the repo, published at https://useagentos.dev/docs/

## Scope & verification — read first

This skill is a condensed operating guide, not the full source of truth.
Rules that prevent broken commands:

- **Never invent flags or subcommands.** If a flag is not written here, run
  `agentos <command> --help` first and use what it prints.
- Command *groups* are exact: it is `agentos providers configure`, not
  `agentos configure provider`; `agentos migrate hermes`, not
  `agentos hermes`.
- If a command is missing from this skill, that is not evidence it does not
  exist — check `agentos --help` before answering "impossible".
- Config keys go through `agentos config get <dot.key>` / `config set` —
  verify a key exists with `config get` before setting it.

## Quick start

```sh
agentos onboard              # first-run setup wizard (or: agentos init, agentos configure)
agentos doctor               # diagnose readiness, print recovery steps and list plugins (loaded tools, load errors) as operator
agentos gateway run          # gateway + Web UI, foreground (default port 18791)
agentos chat                 # interactive terminal chat
agentos agent -m "..."       # one-shot, automation-friendly agent turn
```

### `agentos chat` REPL essentials

The interactive REPL exposes slash commands; the most-used are `/new [title]`,
`/resume <key>`, `/status`, `/permissions ask|auto|bypass|default|status` (`/elevated` alias; this
session's permission mode, `default` clears it; in the owner's own DM only `ask`, `auto`, `default`,
`status`), `/model [filter]`, `/use <model-id>`, `/clear`, `/compact`, `/cost`,
`/save [path]`, `/help`, and `/exit`. Pilot Router tier pins are available
in both gateway and `--standalone` modes:

- `/c0` … `/c3` — pin the Pilot Router to a configured tier for this session.
  The active tier shows in the bottom toolbar (e.g. `tier:c3`) and in
  `/status` until you run `/auto` or exit. The pin is sticky: it does not time
  out, so a forgotten `/c3` keeps billing at `c3`.
- `/use <model-id>` — pin the route to a specific model instead of a tier. Only
  the active provider's models can be pinned, since every turn runs through the
  single configured `llm.provider`; the model inherits the default tier's
  thinking level and pricing baseline. Distinct from `/model`, whose argument
  filters the listing rather than switching.
- `/auto` — restore automatic Pilot Router routing (clear the pin).
- `/goal [objective] [--max-turns N] [--budget-tokens N]` — set a session goal
  (gateway mode and chat channels): after each turn a cheap judge model decides
  `done`, `continue` (queues another turn) or `blocked` (asks you). `/goal`
  shows it; `/goal pause|resume|clear` control it. Capped at 20 turns by
  default; comes back paused after a gateway restart. Settings: `[goals]`
  (`enabled`, `default_max_turns`, `resume_after_restart`,
  `judge_timeout_seconds`); the agent has a deferred `goal` tool to read the
  goal or mark it complete.

A pin withdraws the model's own `router_control` tool, so it cannot route
around the choice. Image turns still go to a vision tier (they are routed
before pins apply), and a pinned turn skips the large-context tier floor — it
fails at the provider rather than being upgraded if the context outgrows the
pinned model. In the Web UI the same pin is set from the route picker in the
chat composer, which also shows which tier automatic routing last chose.

The assistant speaker label on the `◢` marker defaults to `agentos`; override
with the `AGENTOS_ASSISTANT_LABEL` env var. The active input row is framed by a
top and bottom rule so it reads as a distinct box; the bottom toolbar renders
`title · model · [tier:cN]` while typing, with the title sourced from
`/new <title>` or loaded on `/resume`. `agentos chat` runs full-screen by
default: the conversation renders in a scrollable pane above the pinned input
frame (the branded welcome screen shows at the top on launch), so the frame
stays visible while the assistant streams (`PgUp`/`PgDn` scroll history). The
mouse wheel also scrolls when the pointer is over the transcript. Dragging the
left mouse button across the transcript highlights a span in reverse video;
releasing the button copies the plain text (ANSI stripped, CJK width-aware) to
the system clipboard (`pbcopy` / `wl-copy` / `xclip` / `xsel` / `clip`, with
an OSC 52 fallback). Click again to clear the selection. The assistant's
streamed reply is styled inline as it arrives: `#` headings in the brand
accent, `>` quotes with a dimmed bar, `---` rules, tinted list markers,
aligned tables, fenced code blocks streamed in a uniform code color, and
inline `**bold**` / `*italic*` / `~~strike~~` / `code` / `[text](url)`
links. Backticked file names and branch names stand out in the accent
color. Reasoning-model `<think>…</think>` blocks render as a recessive
gray-bar, dim-italic region with the tags hidden, so chain-of-thought
stays visible but never competes with the reply. The render is
write-once (no repaint); `NO_COLOR` or a non-color
terminal downgrades the stream to plain text. In the
multiline input, `Home`/`End` and `Ctrl+A`/`Ctrl+E` move to the current line's
start/end; macOS `Cmd+Left`/`Cmd+Right` work when the terminal maps them to
`Home`/`End`. Set `AGENTOS_CHAT_FULLSCREEN=0` to opt out to native scrollback;
non-TTY contexts fall back automatically.

## CLI map

Top-level: `init`, `onboard`, `configure`, `doctor`, `upgrade`, `chat`,
`agent`, `reset`, plus these groups (each supports `--help`):

`agentos --version` prints the installed version and exits — use it rather
than reading a version out of `uv tool list` or `pip show`.

| Group | Subcommands |
| --- | --- |
| `gateway` | `run`, `start`, `status`, `stop`, `restart` (`--port`, `--bind`, `--listen`, `--config`, `--json`, `--debug`; `--bind-mode loopback\|lan\|tailnet\|custom` on `run`/`start`/`status`/`stop`/`restart`; `restart --force` cancels active turns; `status --deep` adds the installed service), `install` (`--port`, `--config`, `--no-start`, `--json`; macOS LaunchAgent / Linux systemd user unit that restarts the gateway; not on Windows), `uninstall` (`--json`). `restart` restarts a gateway it did not start (desktop app, launchd, systemd, terminal) in place over the `gateway.restart` RPC. Without `--port`, `status`, `stop` and `restart` use the running gateway's port, else the config's; `restart` keeps that port. `run` exits 78 on a config-class failure (bad TOML/config, failed migration, public bind without auth) |
| `config` | `get [key]` (empty key = show all), `set <dot.key> <value>`, `reload [--config PATH]` (owner only: apply the config file, including the owner-only settings neither a file edit nor a restart applies by itself — trading, hooks, tools, permissions, sandbox, auth, safety, workspace_dir/workspace_strict, acp.permission_mode/agent_permission_modes/agents/allowed_*, gateway_control, mcp, skills.install_policy, browser binary/CDP, cors, gateway.bind/public_origin/http, state_dir, observability.otlp_*, observability.activation_ping, work; with no gateway running it records the file as approved for the next start; refused from an agent's session with `config.operator_required`) |
| `env` | `list [--missing] [--category]`, `get <NAME> [--reveal] [-y]`, `set <NAME> --stdin`, `import <NAME>`, `unset <NAME> [-y]` — from an agent's session `set`/`unset`/`import` accept only a skill's or built-in tool's declared credential (e.g. `FIRECRAWL_API_KEY`; never a hot-wallet key such as `UNIV4_LP_PRIVATE_KEY`) and `--reveal` refuses every secret — any name a provider, tool or skill calls secret, and every credential-shaped (`*_KEY`, `*_TOKEN`, `*PASSWORD*`, …), `AGENTOS_*` or gateway-reserved name whatever a skill declares (`env list` masks the same ones): anything else fails with `env.protected`, ask the user |
| `providers` | `list`, `status [id]`, `configure <id> [-m MODEL] [-k API_KEY] [--base-url] [--proxy]` — `claude_cli` / `codex_cli` run turns on the installed, logged-in Claude Code / Codex CLI (a subscription instead of an API key; `-m` is the CLI's own model name, no key or base URL; each has its own Pilot Router tier profile, `claude_cli` `haiku`/`sonnet`/`opus`, `codex_cli` `gpt-6-luna`..`gpt-6.3-astra`, and an agent or session model the CLI cannot run, e.g. `gpt-6.2-sol` on `claude_cli`, is skipped for the router's pick or `llm.model`); `status <id> --json` then carries `cli.found`, `cli.version`, `cli.loggedIn`, and the user logs in with `claude auth login` / `codex login`, never through AgentOS |
| `models` | `list [--provider] [--capability/-c] [--json]` |
| `skills` | `init`, `list`, `search`, `view`, `install`, `uninstall`, `update`, `publish`, `tap add/list/remove`, `learned [show/apply/reject/undo]`, `learned preferences [enable/disable/clear/show/edit/accept/dismiss/revoke/export]`, `stale`, `archive`, `restore`, `pin` |
| `sessions` | `list`, `show`, `rename`, `pin`, `unpin`, `resume`, `abort`, `delete` (`-y`), `export` (`--format md\|json`, `--output`/`-o`; default file `<session-id>.<format>`) |
| `checkpoints` | `list` (`--session`, `--workspace`, `--json`; numbered, newest first), `diff N [PATH]`, `restore N [PATH]` (`--yes`; saves the current state as a new checkpoint first), `prune` — file snapshots taken before file-changing tool calls; in chat `/rollback` (`list`, `diff N`, `N [PATH] --yes`) |
| `acp` | `list` (`--local`, `--json`; every harness id, launch source `override`/`installed`/`package-exec`, missing CLIs, allowed), `doctor [ID]` (`--probe` spawns the harness and runs ACP initialize, 30 s cap; `--local`; exits 1 when ID cannot launch), `run ID "PROMPT"` (`--cwd`, `--mode <harness session mode>`, `--oneshot`, `--resume <acp-session-id>`, `--model`, `--timeout`, `--permissions approve-reads\|approve-all\|deny-all` (default approve-reads: reads allowed, everything else rejected), `--verbose`, `--json`; local, no gateway; reply on stdout, `Stats:` line on stderr; exit 1 on error/refusal, 130 cancelled), `sessions` (`--local`, `--limit`, `--json`; gateway, else `<state>/acp/sessions/`), `cancel KEY`, `close KEY [--discard]` (gateway only). `list`/`doctor`/`sessions` ask the gateway (`acp.agents`/`acp.doctor`/`acp.sessions`) and fall back to local data |
| `wallet` | `status` (`unlockMode` is the mode in force; `storedUnlockMode`/`unlockKeyPresent` show a stored password a manual `trading.unlock_mode` is ignoring; `lockedByOperator` shows a lock the gateway owner set), `setup [--mode auto\|manual]` (default: `trading.unlock_mode`; `manual` there refuses auto, `wallet.unlock_mode_policy`), `mode auto\|manual` (owner-only; `manual` deletes the stored password), `unlock`, `lock`, `list`, `create --label L`, `import --label L (--private-key-stdin \| --keystore FILE)`, `export ADDR (--keystore \| --private-key) [--out FILE]` (`--out` creates a new owner-only file and refuses an existing path, `FILE_EXISTS`), `rename ADDR LABEL`, `remove ADDR [--yes\|-y]`, `primary ADDR`, `balances [ADDR] [--chain base\|robinhood] [--refresh] [--hidden]` (the ledger's last sync; `--refresh` re-reads the chain first, throttled to once per 10 s per wallet; a `chains[].status` of `partial`/`failed` means the amounts on that chain are last-good, not fresh; junk airdrops — unlisted, no pool ≥ $1k, never traded by the wallet — are hidden and not counted, `hiddenCount` says how many, `--hidden` lists them) — the engine's wallet vault (`~/.agentos/wallets/`, a sensitive path the agent cannot read, like the trading ledger `<state dir>/state/trading.sqlite`); `lock` holds until `unlock` with the password, in auto mode and across restarts (nothing signs; due DCA buys and trading triggers wait); `remove` also stops the wallet's DCA mandates, triggers and brackets; passwords come from a hidden prompt or `AGENTOS_WALLET_PASSWORD` (`AGENTOS_KEYSTORE_PASSWORD` for an imported keystore), never argv. Everything but `status`, `list` and `balances` is owner-only: from an agent's connection it fails with `trading.operator_required` |
| `trade` | `status` (swap route, vault, limits, chains; with `--json` also `syncKind` — why the sync in flight runs: `background`, `requested` or `initial`, `null` when idle — `catchUp` — the downtime catch-up sweep's progress while it runs: `chainId`, `wallet`, `from`/`latest` blocks, `scannedUpTo`, `pct`; `null` otherwise — `ledgerRepair` — "full sync required" after a ledger repair migration: run `agentos trade sync --full` once, owner-only — and per chain `rpcUsage` — what the engine sent that chain since the gateway started: `since` (ms) and, per lane, `requests`, `calls`, `failed` (requests with no answer, HTTP ≥ 400 or a non-JSON body; a JSON-RPC error is not counted) and `methods` (calls by method), lane `rpc` = the configured endpoint, `read` = the public node the bulk balance read tries first; `null` until the engine has used the chain; never a URL), `probe` (is the swap route, the AgentOS DEX, reachable; `--json` exits 1 when not ok), `tokens --chain C QUERY`, `quote --chain C --in T --out T (--amount A \| --usd D) [--wallet ADDR] [--slippage P]` (sends the initiator, so `guard.decision` is meaningful; result carries `expiresAt`), `swap --chain C --in T --out T (--amount A \| --pct P \| --usd D) [--wallet ADDR …\|--all-wallets] [--slippage P] [--note N] [--client-id ID] [--wait] [--wait-seconds 1..900] [--as-agent]`, `send --chain C --token T (--to ADDR[=AMOUNT] … \| --file F) [--amount A \| --usd D] [--wallet ADDR] [--note N] [--client-id ID] [--wait] [--wait-seconds 1..900] [--as-agent]` (several `--to` = one multisend batch with a shared `batchId`, judged and approved as one; an agent's send always waits for the user's approval; `--client-id` is an idempotency key — the same id returns the same order instead of trading twice, so reuse it on a retry), `allowances [--chain C] [--wallet ADDR] [--full] [--wait/--no-wait] [--wait-seconds 1..3600]` (live ERC-20 allowances with spender labels and `exposureUsd`; every listed amount is read live, but the Approval logs that find the pairs are re-read at most once a minute per wallet and chain, so a grant made outside AgentOS can take a minute to appear; `--full` rescans from the wallet's start at once, `--wait` polls until the scan has caught up), `revoke --chain C --token T --spender ADDR [--wallet ADDR] [--note N] [--wait] [--wait-seconds 1..900]` (`approve(spender, 0)`; from an agent it waits for approval), `decode --chain C (TXHASH \| --data 0x… [--to ADDR])` (what a tx called and what moved), `network [--fresh]` (head block, block age, gas, RPC latency per chain), `orders [--status S] [--wallet ADDR] [--kind swap\|send\|revoke\|bridge\|lp_collect\|lp_remove\|lp_add] [--limit N]`, `order ID [--wait] [--wait-seconds 1..900]`, `approve ID`, `reject ID [--reason R]`, `history [--wallet ADDR] [--chain C] [--kind swap\|deposit\|withdraw\|gas\|approval] [--limit N] [--hidden]`, `portfolio [--wallet ADDR] [--hidden]` (junk tokens are left out and never counted, dust under $0.10 is listed but not counted; `hiddenCount` says how many, `--hidden` lists them flagged `hidden`), `hide --chain C ADDR` / `unhide --chain C ADDR` (owner-only; the user's choice is final — quoting or swapping a hidden token also shows it again), `sync [--wallet ADDR] [--full]` (`--full` is owner-only), `limits [ADDR]` (default: primary), `bridge quote|create --chain C --to-chain C --token ETH\|USDC\|USDG (--amount A \| --usd D \| --pct P) [--wallet ADDR] [--note N] [--client-id ID] [--wait] [--wait-seconds 1..900]` / `bridge status ORDER_ID\|REQUEST_ID` (bridge between Base and Robinhood Chain through the AgentOS DEX, which picks Relay or Across per quote — `quote.providerLabel`, `refundGuaranteed`; ETH↔ETH and USDC↔USDG only; from an agent `create` always waits for approval; the order is `confirmed` only once the funds landed on the destination chain) — swaps through the AgentOS DEX (the only swap provider, no key) on Base/Robinhood Chain, orders, ledger and PnL. 0x refuses the tokenised stocks (AAPL, TSLA, SPY, … on Robinhood Chain; AAPLc, … on Base), so any pair with one is asked from the AgentOS DEX's Uniswap source automatically (`source=uniswap`, no key needed); if that source cannot take the pair the DEX's own error is returned, there is no other provider to switch to. Verified tokens and tokenised stocks come from the AgentOS token lists (`github.com/use-agent-os/agent-os-token-list`), re-checked every 15 minutes. `markets <token> [--chain base\|robinhood] [--side all\|quote\|base] [--min-tvl USD] [--limit N] [--lookalikes] [--deep]` lists every pool a token trades in, on every DEX (default chain robinhood: `agentos trade markets NVDA --chain robinhood --json`). The gateway decides which connections are an agent's (any agent token, even an unknown one — a `cron --script` job carries one too — / on Linux, a process the gateway spawned: an agent shell, `execute_code`, an ACP harness / an exec window / nothing presented; a sign of an agent always beats a secret. The gateway owner proves who they are with the desktop's secret at spawn, or `<state dir>/wallets/operator.secret` (follows `AGENTOS_STATE_DIR`), rewritten by the gateway at every boot and read by the CLI only outside an agent's session — never when `AGENTOS_AGENT_TOKEN`/`AGENTOS_SESSION_KEY`/`AGENTOS_AGENT`/`AGENTOS_ACP_LEASE` is present or a gateway is among its ancestors — honoured over the WebSocket only and not while any agent shell or `execute_code` run is open; against a gateway on another machine, a control connection that authenticated with the gateway token from an address that is neither loopback nor one of the gateway host's own addresses is the owner's unless it presents an agent token): agent swaps obey `trading.approval_threshold_usd` (not applied to the buys and fires of an approved DCA mandate, trigger or bracket: that approval covers their size), `trading.daily_cap_usd` (0 = agent swaps off; in-flight orders count), `trading.agent_max_price_impact_pct` (above → approval; an order worth at most `trading.agent_price_impact_floor_usd`, default 1 USD, skips it) and `trading.agent_max_slippage_pct` (above → `trading.slippage_too_high`); `approve`/`reject`, `hide`/`unhide` and `sync --full` fail for an agent with `trading.operator_required`, `wallet status`/`trade status` omit `vaultPath` for an agent, and `config set trading.*` is refused for an agent too (rejected as an invalid request; only the gateway owner can change those keys). Swap targets and approval spenders are pinned to the provider's known contracts (any other address in a quote is refused); the gas limit is the provider's or the estimate + 20 %, and an order the wallet cannot fund (value + gas at the quoted fee) is refused before signing. `--note` is stored sanitised (control/bidi characters dropped, whitespace collapsed, 240 chars). Other `trading.*` keys: `enabled`, `aggregator_base_url`, `aggregator_trusted_spenders` (extra aggregator spender/target contracts, bridge contract included, on top of the built-in pins, a JSON list of verified 0x addresses; owner-only like every `trading.*` key), `rpc_urls`, `approval_ttl_seconds`, `default_slippage_pct`, `unlock_mode`, `sync_interval_seconds`, `price_ttl_seconds`. With `--json`, argument errors are `{"error":{"code":"INVALID_ARGUMENT",…}}` on stderr, exit 2 (see the `wallet-trading` skill) Per chain, `authPausedUntil`/`authPauseReason` report the refused-key pause (when the background sync asks again, in ms, and the refusal scrubbed of the keyed URL; both `null` when no pause is running). |
| `flows` | Image Flows (node graphs built in the desktop's Flows editor), over the gateway's `flows.*` RPC: `list [--json]`, `show <id\|name> [--json]` (nodes, public inputs), `nodes`, `models` (availability + the missing key: `SURPLUS_API_KEY` / `OPENROUTER_API_KEY` / `OPENAI_API_KEY`, prices), `run <id\|name> [--input name=value]... [--to NODE] [--json] [--no-wait] [--timeout S]` (waits, prints status, n/m nodes, cached count, cost, saved PNG paths; exit 0 done, 1 failed/cancelled/timeout, 2 bad input), `runs [<id\|name>] [--limit N] [--json]`, `stop <run_id>`. `run`/`stop` are owner-only: from an agent's shell they fail with `flows.operator_required` — as an agent, use the `flow_list` / `flow_run` tools instead (cost above `[flows].agent_cost_limit_usd`, default $0.50, waits for the user's approval) |
| `cron` | `list`, `status`, `add` (also takes `--session-key`, the chat a job reports into), `update` (both take `--job-kind`, `--script`, `--script-arg`, `--workdir`, `--mode ask\|auto\|bypass` (the job's permission mode; a new agent_turn job the owner creates without it runs at the owner's current mode, never above `auto`; what the mode would ask about is refused at once in the run and all its subagents, nothing waits for approval), the older `--elevated` (= `--mode auto`) / `--elevated-mode bypass\|full` (= `--mode auto` / `--mode bypass`; neither combines with `--mode`) / `--no-elevated` (no mode: no shell), `--delegation`/`--no-delegation` (let an agent_turn job start subagents and wait for them; off by default), `--acp <harness ids>` / `--acp-mode approve-all\|approve-reads\|deny-all` / `--no-acp` (let an agent_turn job's run start those ACP coding harnesses with that fixed mode, `approve-all` when omitted on a new grant, the job's own mode on `update`; never `ask`), `--dev` (a dev job: `--elevated` (`--mode auto`), `--delegation` and `--acp` for every installed harness, or the ones `--acp` names, in one flag), `--tool-policy`, `--concurrency forbid\|replace\|allow`; the policy's `profile` must be one of `coding`/`full`/`memory_only`/`messaging`/`minimal`, or be omitted), `remove`, `run`, `runs`. `remove` and `run` ask first: pass `--yes`/`-y` from a script or an agent's shell, where stdin is not a terminal and they exit 2 (`confirmation required`) instead of waiting. `list --json` rows carry `concurrency` and `health` (`consecutive_failures`, `last_error`, `degraded` = 3+ failures in a row). `list --json` rows also carry `permissionMode` (`ask`/`auto`/`bypass`, `null` for a job with no mode; `elevated`/`effectiveElevated` keep the stored words `on`/`bypass`/`full` for the same three), `acp` (the harness grant or `null`) and `missingGrants` (what an agent_turn job cannot do with the grants it has: no shell, no subagents, no harness, or a read-only harness; `add`, `update` and `status` print it, since such a job still runs and reports success). `--delegation`, `--acp`, `--dev`, `--mode` (`--elevated`/`--elevated-mode`) and `--script` are owner-only: from an agent's shell `add`/`update` fail with `cron.operator_required`, as does any `update` of a job that has one, except `--disabled`. From an agent's shell it lists and drives only its own agent's jobs made from its own session or one it spawned (or bound to them), and refuses `--agent` of another agent, the `main` target and `system_event` jobs |
| `channels` | `list`, `status`, `types`, `describe`, `native-commands`, `add`, `remove`, `enable`, `disable`, `edit`, `start [NAME] [--yes]` (no name: start every stopped channel and leave safe mode), `restart`, `logout`, `pairing …`. `status` shows each channel's `state` (`connected`/`disconnected`/`stale-socket`/`stuck`/`retrying`/`start_failed`/`stopped`/`terminal`/`blocked`) and whether safe mode is on; `--json` rows add `last_event_at`, `terminal_reason`, `start_error`, and `health_policy` holds the auto-restart policy and the last sweep/thaw |
| `memory` | `status` (`--deep`, `--agent`, `--json`), `index` (`--force`, `--agent`, `--json`), `list`, `search`, `show`, `ingest`, `curated`, `embedding-download`, `raw-fallbacks …`. Without `--agent` no agent is named: you get `main`'s memory, an agent's shell gets its own agent's; from an agent's shell another `--agent` is refused |
| `sandbox` | `status` (prints the posture and `Permission mode:`), `on` (sandboxed posture; clears `permissions.mode`), `bypass` (host execution, `permissions.mode = "auto"`), `full` (host execution, `permissions.mode = "bypass"`), `reset` (= `bypass`) |
| `search` | `list`, `status [provider]`, `query`, `configure` |
| `auth` | `login xai` (`--no-wait`/`--resume`/`--json` for non-blocking use), `status`, `logout xai` — xAI OAuth (SuperGrok / X Premium+) for `x_search`; tokens in `~/.agentos/auth.json`, never printed |
| `configure x-search` | xAI X (Twitter) search: `--api-key-env`, `--x-search-model`, `--x-search-reasoning-effort`, `--no-x-search-enabled`; catalog via `onboard catalog x-search` |
| `cost` | usage and estimated cost report since the per-call history began (`usage.db`; `--start-date`/`--end-date` are UTC days; from an agent's shell, that agent's own usage only; refused with `usage.operator_required` in the user's terminal while an agent's shell command runs; a dim line names the basis: first recorded call, or lifetime session totals); `savings` for the Pilot Router savings report (`--pdf`) |
| `usage` | `quota` (`--json`): the Claude Code and Codex subscription windows (5-hour, weekly) with % used, reset time, source and a `stale` flag, as the CLIs reported them in runs the gateway made (RPC `usage.quota`, refused to agents with `usage.operator_required`; nothing is fetched online) |
| `diagnostics` | `status`, `on`, `off` |
| `migrate` | `openclaw`, `hermes` (`--source`, `--profile` (hermes only: profile under `~/.hermes/profiles`), `--preset user-data\|full`, `--apply`, `--migrate-secrets`, `--overwrite`, `--include`, `--exclude`, `--skill-conflict skip\|overwrite\|rename`, `--persona-conflict` (openclaw only), `--json`; dry-run without `--apply`); bare `migrate` auto-detects `~/.openclaw` / `~/.hermes` |
| `agents` | `list` (`--bindings`, `--json`), `add` (`--model`, `--description`, `--workspace`, `--name`, `--bind TYPE[:ACCOUNT][:group=ID\|:direct=ID]` repeatable, `--json`), `delete` (`--force`/`-f`, `--json`), `bind --agent ID --channel TYPE` (`--account NAME`, `--peer-kind group\|direct --peer ID`, `--guild ID`, `--team ID`, `--comment`, `--force`, `--json`; refuses a match another rule has, refuses an unknown agent unless `--force`, warns on a disabled one), `unbind` (same match flags = exact rule, `--index N` = rule #N only, or `--agent ID --all` with no match flag), `bindings` (`--agent`, `--json`; in the order tried). Routing: most specific rule wins (peer > peer kind > guild > team > account > channel; a thread's own rule beats its parent channel's), then config order; no match, or a bound agent that is unknown/disabled = the channel entry's `agent_id`. Slack ids stored upper-case; an agent cannot change a channel entry's `agent_id`. Gateway restart needed. RPC `agents.bindings.list\|add\|remove`, owner only |
| `mcp` | MCP *client* servers in `[[mcp.servers]]`, config file only (`--config PATH`, `--json`): `list`, `status` (adds counts), `add <name>` (`--command C [--arg A]… [--cwd D] [--env K=V]…` for stdio, or `--url U [--transport sse\|streamable_http] [--header K=V]… [--oauth]`; `--include`/`--exclude` tool globs, repeatable or comma-separated; `--tool-timeout`, `--connect-timeout`, `--disabled`, `--replace`), `remove` (also deletes the saved OAuth sign-in), `enable`, `disable`, `probe <name> [--timeout S]` (connects from the CLI process, lists tools and which the filter registers, closes; exit 1 when unreachable), `doctor <name> [--probe]` (validates the definition, then optionally probes; exit 1 on error). `mcp` is owner-only: with a gateway running a write is held until `agentos config reload`, and applies on restart. File-only keys: per-server `defer_loading` (`"auto"` \| `true` \| `false`: keep its tool schemas behind `tool_search`; auto defers past `mcp.defer_tool_threshold` = 8 tools on one server or `mcp.defer_total_tool_threshold` = 20 across all), `mcp.instructions_max_chars` (2000; server-written text quoted in the system prompt's "Connected MCP Servers" section, `0` = none) |
| `mcp-server` | `run` (MCP bridge) |
| `replay` | `--session`/`-s`, `--turn`/`-t` — print a recorded turn; no tools are re-executed |
| `dist` | emit workspace-state.json (`--output`/`-o` writes a file instead of stdout) |
| `reset` | `--key <session-key>` — rotate a session to a fresh transcript |
| `onboard` | first-run setup / `status` |

Built-in channel types are `discord`, `email`, `slack`, and `telegram`; use
`agentos channels types` as the authoritative catalog. Config migration backs up the
file before removing entries for retired built-in channel types.

Slack webhook entries use `webhook_path`. Omitted or empty means automatic: the
first enabled webhook account in config order keeps `/slack/events` no matter
how many other webhook accounts are enabled, so adding a second account never
changes an already-configured account's Request URL. Every other enabled
webhook account with no explicit path gets `/slack/events/<account_name>`.
Disabled and Socket Mode entries do not count, or count as "first". Non-empty
paths supplied with `channels add slack --field webhook_path=…` take
precedence. Automatic names (for every account but the first) must use
letters, digits, `.`, `_`, `~`, or `-` and cannot be `.` or `..`; use an
explicit path for other names. Configure each Slack app's Events API,
Interactivity, and slash-command Request URLs to match, then restart the gateway.
Duplicate webhook paths with overlapping HTTP methods cause a startup error.

Discord and Slack admit only user ids in `allowed_user_ids` and, with
`pairing_enabled = true`, paired senders; with neither set the channel refuses
every inbound message, slash command and approval button (doctor:
`channel.<name>.admission_closed`). Fix with `agentos channels edit <name>
--field allowed_user_ids=<id,...>` or `--field pairing_enabled=true`, then
restart the gateway. Never suggest opening a channel to everyone.

Telegram direct messages always require pairing. Use `agentos channels pairing
list <name>`, `approve <name> <code>`, `deny <name> <sender-id>`, `revoke
<name> <sender-id>`, or `clear-pending <name>` (also for Discord/Slack
channels with pairing enabled). Pairing is binary and has no
admin/owner tier. Telegram groups are disabled by default; enable them only
with explicit `group_chat_ids`, paired senders, and the desired mention
requirement. Telegram and Discord replies show typing for the whole turn and
arrive as one finished message; `stream_replies = true` live-edits the reply
instead.

The `email` channel is IMAP polling in, SMTP out, and needs no platform app
registration. `allowed_senders` is a required fail-closed From-address
allowlist (exact addresses or `*@domain` patterns); one mail thread is one
session.

Platform-native interactive tool approvals (Slack block actions, Telegram inline keyboard callbacks, and Discord message components) let the gateway owner approve or deny gated tool executions directly using interactive buttons. For security, these approvals are restricted to channel DMs (never group chats), access-gated by evaluating the clicker's sender ID against the channel's sender admission (pairing or `allowed_user_ids`), and strictly session-bound to their originating chat context.

## Configuration

File resolution (highest precedence first):

1. Environment variables
2. `./agentos.toml` (current directory)
3. `~/.agentos/config.toml` (user-global; `AGENTOS_STATE_DIR` moves `~/.agentos`)
4. Built-in defaults

Most commands accept `--config <path>` to target a specific file. On load,
AgentOS auto-migrates outdated config schemas and writes a backup next to
the file before rewriting it.

Environment variables live in `~/.agentos/.env` and are managed with `agentos
env`, not `agentos config`. Use them for credentials skills and external
binaries read. `agentos env list` shows every variable AgentOS knows about,
whether it is set, and which skill or provider needs it — values are masked
unless you ask for `agentos env get <NAME> --reveal`. Names that steer
subprocess execution (`PATH`, `LD_PRELOAD`, `EDITOR`, …) or runtime posture
(`AGENTOS_AGENT_PERMISSIONS`, `AGENTOS_GATEWAY_TOKEN`, …) or outbound routing
(`HTTP_PROXY`, `AGENTOS_LLM_PROXY`, `AGENTOS_TRUST_ENV`, … — proxy names in any
casing) cannot be written through AgentOS; edit
the file by hand if one is genuinely needed. When
`agentos env list` reports a variable's source as `process env`, the shell
that started the gateway exported it and that value wins over the file.

Shell commands inherit most of that environment, so `gh`, `aws` and friends
work as they do in your own shell. The gateway token and the sandbox guard
switches are withheld; `AGENTOS_STRIP_PROVIDER_ENV=1` withholds AgentOS's
provider keys too. Under the bubblewrap sandbox a command sees only the
sandbox allowlist (`PATH`, `HOME`, `LANG`, `LC_ALL`, `TERM`, `SHELL`, `USER`,
`LOGNAME`, `HOSTNAME`, `PWD`), proxy and CA settings (`HTTP(S)_PROXY`,
`NO_PROXY`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, …) and the names a loaded
skill declared. Command output is capped while it is read (host
`exec_command`: first 1 MiB; a cut result ends with `[output truncated: …]`),
so send large output to a file. What a command leaves running in its process
group stops when it returns; use `background_process` for servers. A process
it detached with `setsid` keeps running unless `[sandbox] reap_detached` is
on (Linux). `execute_code` is the
opposite — it forwards a small fixed allowlist, and a skill reaches its own
key there by declaring `metadata.agentos.requires.env: [NAME]`, which is added for the session that
loaded the skill. Prefer that, or `$NAME` in a shell command, over pasting a
key into a payload: outbound tools refuse credential *material* (private keys,
`sk-ant-…`/`ghp_…`/`AKIA…` provider keys, DSN passwords), and command output is
masked before it reaches you. An opaque API key in an `Authorization` or
`x-api-key` header is fine and is not refused.

Main `agentos.toml` sections (full commented reference:
`agentos.toml.example` in the repo):

| Section | Controls |
| --- | --- |
| top-level | `workspace_dir`, `state_dir`, logging, `search_provider`/`search_api_key`, timeouts, and the in-memory registry ceilings `registry_session_max_entries` (default 512), `registry_cache_max_entries` (default 512), `registry_cache_ttl_seconds` (default 900) — how much per-session state one long-lived gateway process retains; provider retries: `agent_max_provider_retries` (default 6) same-model retries of rate limits, overloads and transport blips, within `agent_retry_budget_seconds` (default 90; waits plus failed attempts, each attempt at most 10 s; the first retry is always made unless its wait alone is longer; `0` = count only), and `agent_timeout_context_recovery` (default true: after a repeated timeout on a large request, compact older context once and retry before failing over) |
| `[x_search]` | xAI-backed X (Twitter) search: `enabled`, `model` (default `grok-4.5`), `api_key`/`api_key_env` (`XAI_API_KEY`), `reasoning_effort`, `timeout_seconds`, `total_timeout_seconds`, `retries`. The `x_search` tool is hidden until a credential resolves |
| `[browser]` | Browser automation via `agent-browser`: `enabled`, `headless`, `cdp_port` (0=managed; >0 attaches to your Chrome, localhost only) + `attach_confirmed`, `tab_indicator` (marks the tab the agent works in), `allowed_domains`, `persist_profile`, `dialog_policy`, `restrict_evaluate`. The `browser` tool is hidden until the binary is installed (`npm install -g agent-browser && agent-browser install`) and, with `cdp_port` set, until `attach_confirmed = true`; once available it is in every request from the first turn (not loaded through `tool_search`); it is found on `PATH` or in the usual npm global dirs (nvm, fnm, Volta, Homebrew…), else set `binary_path`. See docs/features/browser.md |
| `[llm]` | `provider`, `model`, `api_key`, `base_url`, `proxy`, `[llm.provider_routing]`, `[llm.repetition_guard]` (`enabled` default `true`; cuts a response that loops on the same line/paragraph/phrase after its first copy, continues once, then ends the turn with `repetition_detected`; thresholds `first_check_chars` 16000, `tail_chars` 64000, `window_chars` 60, `min_repeats` 5, `min_coverage` 0.5) |
| `[agentos_router]` | router on/off, `strategy` (`pilot-v1` \| `llm_judge` \| `jev`), tier settings under `[agentos_router.tiers.c0..c3]`; `jev` (experimental) reads its key from `TYPESAFE_API_KEY` and is tuned under `[agentos_router.jev]`; `effort_by_tier` (default `true`) lowers the shipped tier thinking level on cheap tiers (c0 at most `low`, c1 at most `medium`) without changing the model; router-control pins and a tier `thinking_level` set to something other than the shipped value are kept — `false` keeps each tier's level |
| `[skills]` | skill filtering/injection: `filter_strategy`, `filter_top_k`, `injection_mode`, `max_skills_prompt_chars` (default 28000), `max_skill_view_chars` (default 10000, 0 disables); `[skills.install_policy]` (`enabled`, `command`, `args`, `pass_env`, `timeout_seconds`) runs the owner's scanner on every hub install |
| `[learning]` | background learning review: `mode` (`off` \| `propose` default \| `auto`), `review_interval_turns` (10), `review_interval_tool_iterations` (15), `max_digest_chars`, `max_proposals_per_review`, `max_pending`, `timeout_seconds`, `excluded_run_kinds`; `[learning.curator]` `enabled`, `stale_days` (30), `interval_hours` (24); the review is the auxiliary task `learning_review` |
| `[tools]` | model-visible tools and policy; `[tools.invoke] allow` lifts named tools for `POST /api/v1/tools/invoke`, which otherwise runs only tools declared read-only and never shell, file/memory writes, spawning/sending, cron, gateway, browser, paid media or trading (404 there); file-only (config RPCs cannot add an entry); `[tools.node] enabled` (default `false`, file-only, owner-only) gives the agent the `node` tool in a turn the owner typed, never in a subagent, cron, channel or API turn; `enabled = false` runs providers in plain-text mode; `profile` (`full` \| `coding` \| `messaging` \| `memory_only` \| `minimal`) sets the base allowlist — `agentos context` prices each one; `defer_loading` (default `true`) leaves the long tail of tools (audio, skill authoring, `x_search`, `http_request`…) out of each request until the model loads them with `tool_search` — set `false` to send every tool (a `codex_cli` turn always gets every tool: that CLI cannot take a new one mid-turn); `parallel_calls` (default `true`) asks for several independent tool calls in one response (`parallel_tool_calls: true`) on providers known to accept the field (api.openai.com and OpenRouter) — `false` sends nothing, as before; `loop_guard` (default `enforce`) warns the model when a tool call keeps returning the same result (or two calls alternate), then answers the repeat without running it, and ends the turn with `loop_detected` on a second repeat — `observe` only logs; it resets on every new message |
| `[memory]` | memory source and embedding model, `[memory.nudge]` (memory review every `interval` user turns, and with `before_compaction` (default true) once more before a proactive or manual compaction of a private chat, bounded by `timeout_seconds`; skipped when the compaction would summarise nothing and for compactions forced by a full context); `recall_timeout_seconds` (default 1.5) is the hard deadline for an external `[memory.provider]` recall and for the proactive-recall trigger search: a late recall does not hold the turn, it finishes in the background and stands in on the next turn if that one is late too; `[memory.recall]` proactive recall before each interactive turn (`enabled` true, `mode` `escalate` \| `always` \| `off`, `trigger_min_score` 0.65, `trigger_max_hits` 3, `max_injected_chars` 1800, `deep_timeout_seconds` 8, `deep_max_summary_chars` 400, `deep_max_results` 6, `provider`/`model` for the deep-recall call; empty inherits the session's chat model (pinned session model > agent model > router hold > `[llm]`) with thinking off; `AGENTOS_MEMORY_RECALL_MODEL` / `[auxiliary.tasks.memory_recall]` override); inspect or pause per session with `agentos memory recall status\|pause\|resume --session <key>` |
| `[acp]` | external coding harnesses over ACP: `enabled` (default true), `default_agent` (`claude`), `allowed_agents` (`["*"]`), `permission_mode` (`ask` approval queue \| `approve-reads` \| `auto` everything but a command that cannot be taken back, which is asked or, with nobody to ask, rejected \| `approve-all` \| `deny-all`), `agent_permission_modes` (per agent id, the mode of the harnesses that agent spawns, for every chain running as it; owner-only; each harness turn runs under the strictest of its spawn mode and the live modes of its agent and the sending agent, so removing an entry reaches existing sessions; gateway-wide `deny-all` overrides every entry; an `approve-all` or `auto` agent must spawn with `worktree=true` or into `allowed_cwds`, which sets where the harness starts, not a boundary), `owner_worktree_mode` (default unset: the mode of a harness in a managed worktree for a chain the owner started at the console or in their own DM, when the agent has no entry; unset it follows that turn's `permissions.mode`, read each turn and never saved, and so does such a chain's harness in an `allowed_cwds` directory: Auto is `auto`, so it edits and runs commands unasked and only a command that cannot be taken back comes to the owner, Bypass is `approve-all`, Ask keeps `permission_mode`, so each prompt comes to the owner; an explicit value always wins for managed worktrees (`approve-all` never asks, `ask` always asks) and puts `allowed_cwds` back on `permission_mode`; the live workspace keeps `permission_mode` under every permission mode, Bypass included, and so does a turn anyone else sends to that session; owner-only); a `harness_mode` that may stop the harness asking (`acceptEdits`, `bypassPermissions`, `full-access`, `yolo`, unknown ones) needs `approve-all` (`ACP_HARNESS_MODE_NOT_ALLOWED`), `non_interactive_permissions` (`fail` \| `deny`), `approval_timeout_s` (900), `turn_timeout_s` (0 = none), `max_concurrent` (8), `persistent_idle_s` (1800; an idle `persistent` harness that advertises `loadSession`, with no turn queued, reply or wake owed, prompt open or child running, is stopped, along with background processes it started, and its next turn reloads the conversation; 0 = never), `state_dir` (default `<state>/acp`), `isolate_codex_home` (true), `install_missing_adapters` (true; allows the `npx -y`/`uvx` adapter download), `stream_delivery` (`live` default, text streams into the child session \| `final_only`), `[acp.agents.<id>]` `command`/`args`/`env` (launch override or a new harness id). Restart the gateway after changes. See docs/acp-agents.md |
| `[[bindings]]` | route inbound channel messages to agents: `agent_id`, optional `comment`, `[bindings.match]` `channel` (entry type, required), `account` (entry name; unset = every entry of the type), `peer_kind` (`group`\|`direct`) + `peer_id`, `guild_id` (Discord), `team_id` (Slack). Most specific wins, then config order; unmatched = entry `agent_id`. An unknown/disabled agent is a doctor warning, not an error. A chat moved to another agent starts a new session. Restart the gateway after changes. See docs/agents.md#routing |
| `[sandbox]` | `sandbox`, `default_level` (DISABLED/STANDARD/STRICT/LOCKED), `backend`, network/mounts; `reap_detached` (default `false`, Linux host `exec_command`): stop everything a command left running, including what it detached with `setsid`, at command end — off so build daemons and `pg_ctl start`-style services survive. Owner-only, restart to apply |
| `[permissions]` | `mode` = `ask` \| `auto` \| `bypass` (unset = `auto`): the one permission setting, for work the owner started (console, desktop, CLI, the owner's own DM, jobs the owner created, their subagents). `ask`: every change (file edit, command that is not read-only) asks first. `auto`: ordinary work runs, in and outside the workspace; commands that cannot be undone (any `rm` except one whose every target is a literal entry directly in `/tmp`, e.g. `rm -f /tmp/out.json`, `git push --force`, `git reset --hard`, `sudo`, `DROP TABLE`, `DELETE FROM`, `kubectl delete`, `terraform destroy`, a package publish, …; plus anything on a warnlist the owner set in `AGENTOS_SAFE_BIN_WARN`) and secret files (a real `.env`, SSH keys, cloud credentials; not `.env.example`-style templates) ask. `bypass`: nothing asks except moving money. `auto_judge` (default `false`, opt-in, `auto` only): when `true`, before a command that cannot be undone asks, one small model call (auxiliary task `permission_judge`) reads the message the owner typed for this turn plus the command and lets it run unasked when it is plainly what the owner asked for and touches only what they named; anything else, any failure, and every turn the owner did not type (cron, subagent, queued turn, unproved console) asks as before; a forwarded/voice/merged message, a turn another message followed, and a command with `$VAR`, `$(...)`, a glob, a pipe, `;`/`&&`, `sudo`, `eval` or `xargs` are never judged; never for secrets or money; `agentos config set permissions.auto_judge true` turns it on (owner only, as is `[auxiliary.tasks.permission_judge]`, its model). In every mode AgentOS's own vault/wallets, `unlock.key`, `operator.secret`, trading ledger, approval-queue database, skill-signing keys and config file are refused, and so is deleting `/`. A turn the owner did not start (group chat, another sender, API request) has no mode: conservative as before, never reaches a secret file. Older keys still load: `default_mode` (read only when `mode` is unset: `off`/`on` → ask, `bypass` → auto, `full` → bypass; `off` with no `mode` keeps the sandboxed posture), `cron_default_mode` (no effect on a run), `owner_dm_mode` = `off` \| `on` \| `bypass` (unset by default: the owner's own Telegram/Slack/Discord DM, a sender in that channel entry's `setup_approvers`, follows `mode` but never above `auto`, so `ask` asks with Approve / Deny buttons in the chat and `auto`/`bypass` both run as `auto`; an explicit `on` = ask, `bypass` = auto, `off` = unattended like any other chat). On load, a config with `default_mode` `on`/`full` and no `mode` gets the matching `mode` written, and a file last saved before 2026.12.5 (its `version`) loses `owner_dm_mode = "on"` and `[acp] owner_worktree_mode = "approve-all"` (defaults those releases saved, not choices); the file is backed up first. Owner-only: an agent's config write is refused |
| `[scheduler]` | `startup_agent_delay_seconds` (default 120; 0 = none): agent jobs missed while the gateway was down wait this long after boot; reminders and script jobs catch up at once (at most 5, staggered over 10 s). Restart the gateway after changes |
| `[auth]` | gateway admission: `mode` (`none` on loopback, `token`, or `trusted-proxy` behind an authenticating reverse proxy), `token`, `trusted_proxy` (proxy IPs or CIDR blocks; `X-Forwarded-For` is read only from them, right to left); `[auth.rate_limit]` throttles wrong tokens per client address, whatever its `Origin` (`enabled`, `max_failures` 10, `window_seconds` 60, `lockout_seconds` 300, `exempt_loopback` true — loopback is only slowed down, except browser attempts, which have their own lockable budget): a locked-out client gets HTTP 429 + `Retry-After`, or `UNAUTHORIZED` with `details.code = "AUTH_RATE_LIMITED"` on the WebSocket; `[auth.devices]` `mode` (`off` default \| `required`: a connection from another machine must prove a paired device key on top of the gateway token, on the WebSocket and every `/api/*` route, else `DEVICE_REQUIRED`; connections from the gateway's own machine are unaffected; pair machines with `agentos devices pair` / `enroll` before turning it on, or every remote client is locked out (a browser pairs a passkey on the console's own screen with the same code; that needs an https `[gateway] public_origin`, and from a browser every trading or wallet write, settings change and tool approval is a signed request: the console lists what is signed and asks the passkey each time); the paired set lives in `<state_dir>/wallets/devices.json`, sealed with the vault's key; see docs/remote-access.md#paired-devices); `unlock_idle_minutes` (default 15, 0-1440) and `unlock_max_hours` (default 8, 1-168): a paired browser's chat runs at Ask until its passkey unlocks that chat (`chat.unlock`, signed), and the unlock lapses after that many minutes with no turn from that browser (`0`: no unlocking, and live unlocks end when the change applies) or that many hours at most; see docs/remote-access.md#chats-from-a-browser) |
| `[gateway]` | `bind` (`loopback` \| `lan` = 0.0.0.0, token required \| `tailnet` = `tailscale ip -4` address + 127.0.0.1, never a wildcard \| `custom` = `host`; unset = `host` decides), `public_origin` (the https origin a public console is opened at; required before the Control UI starts on a public address), `config_reload` (default true: edits to the active config file apply live, restart-only keys are reported as pending; changes to the owner-only settings — `trading`, `hooks`, `tools`, `permissions`, `sandbox`, `auth`, `safety`, `workspace_dir`, `workspace_strict`, `acp.permission_mode`, `acp.agent_permission_modes`, `acp.non_interactive_permissions`, plus `gateway_control`, `mcp`, the ACP launch settings, `skills.install_policy`, the browser binary/CDP settings, `cors`, `control_ui.allowed_origins`, `gateway.bind`/`public_origin`/`http`, `state_dir`, `observability.otlp_*`, `observability.activation_ping`, `work` — are *held*, never applied from a file edit alone and not by a restart either (boot runs on the values approved in `~/.agentos/config-approval.toml`), until the user runs `agentos config reload`; `agentos doctor` lists them); `[gateway.http]` `chat_completions` (default false; restart to turn on if it was off at startup) serves OpenAI-compatible `GET /v1/models` and `POST /v1/chat/completions` (set `stream: true` for SSE text), where `model` is `agentos` or `agentos/<agent_id>` and the gateway token runs any agent's turns — refused with `auth.mode = "none"` unless loopback with no `public_origin`; `max_body_bytes` (4 MiB), `read_timeout_s` (60), `max_concurrent_completions` (8 in flight and 8 bodies uploading, then 429); the OpenAI `user` field maps to a session keyed with the secret in `<state_dir>/openai-user-key`; owner-only, see docs/http-api.md#openai-compatible-endpoints |
| `[gateway.http]` | `chat_completions` enables the OpenAI-compatible API. `model_override_allowlist` limits `X-AgentOS-Model` to exact provider model IDs. Omit for all listed IDs, use `[]` to disable overrides. `[[gateway.http.api_keys]]` (`name`, `key_hash`, optional `agents` = the agent ids the key may use, unset = all; optional `rate_limit_per_minute` = its completion requests per minute, unset = no limit of its own; optional `own_sessions = true` = the key continues only sessions it created): keys good for the two `/v1` endpoints only, in token mode; the user makes one with `agentos gateway api-key <name>` (prints the key once and the entry, writes nothing) and applies it with `agentos config reload`. |
| `[control_ui]` | `allowed_origins` for reverse-proxy setups (joins the origin allowlist with `cors.allowed_origins` and `[gateway] public_origin`; every bind refuses other browser origins except a private same-origin address or the gateway's own localhost); `show_thinking` (default true) streams model reasoning to the WebUI as collapsible blocks — WebUI-only, channels never receive it |
| `[updates]` | `notify` (default true) — the once-per-24h "new release available" notice |
| `[artifacts]` | `legacy_session_key_urls` (default true): the deprecated `?sessionKey=` artifact/attachment URLs keep working this release; clients mint ticketed URLs with the `artifacts.download` RPC (5-minute, connection-bound `/api/v1/artifacts/download/<conn>/<ticket>`, no auth header) |
| `[push]` | `web_enabled` (default true) — Web Push for approval prompts (the console's Settings toggle; VAPID keys in `<state_dir>/web_push_vapid.json`), `vapid_subject` |
| `[plugins]` | `enabled` (default `[]`): names of installed plugins (entry point group `agentos.plugins`) the gateway imports at boot; each may register tools named `plugin_<plugin>_<tool>`, gated by the normal tool policy. Gateway methods listed under `methods` in `plugins.list` are callable only by the local owner via `plugins.call`. HTTP POST paths listed under `routes` require a direct local desktop operator connection. The `hooks` list shows one-shot before-tool approval checks (web and desktop console only, retry there from the terminal or a channel) and `channels` lists managed adapters named `plugin.<plugin>.<channel>`. Enabling one runs its code in the gateway with the gateway's authority. Owner-only: an agent's config write is refused and a file edit is held until `agentos config reload`; restart to apply. `agentos doctor` lists each plugin with what it loaded or why it did not |
| `[hooks]` | inbound webhooks `POST /api/v1/hooks/agent\|wake\|<name>`: `token` (own bearer, never the gateway token; unset = routes 404), `rate_limit_per_minute` (60), `max_sessions_per_hook` (1 per rolling hour), `[hooks.routes.<name>]` `agent`/`session_key`/`template` (`{{ payload.a.b }}`); `[hooks.lifecycle]` `startup`/`shutdown`/`pre_restart` shell commands (`/bin/sh`, not run on Windows; budgets 10/5/10 s). `token` and `lifecycle` are file-only (config RPCs refuse to set them) |
| `[work]` | answer mentions of the agent's own GitHub account in one repository's issue and pull request comments: `enabled` (default `false`), `accept_mode` (`observe` default \| `off`), `agent_id` (its own agent with `skills = []`, never `main`), `max_runs_per_day` (20 accepted mentions per 24 h), `[work.github]` `repo` (`owner/name`), `gh_config_dir` (that account's `gh` login, under `~/.config/gh/`), `account_id`, `poll_seconds` (60), `allowed_users` (`[{ id, login }]`, only the numeric `id` counts), `[work.change]` (changing code on request, `enabled` default `false`: `allowed_users`, also in `[work.github]`, and `check_command`, a list such as `["make", "test"]`; the owner approves each change on the GitHub page before a draft pull request is opened; Linux with `bubblewrap` and a user session only). A turn that answers can only use `list_dir` and `read_file` in that agent's workspace. Owner-only (an agent cannot change it), read at startup; after a live change nothing runs until the restart. See docs/github-work.md |
| `[acp]` | ACP coding harnesses spawned with `sessions_spawn(runtime="acp")`: `allowed_cwds` (default `[]`) lists extra directories a harness may use as `cwd` besides the agent workspace and managed worktrees; the workspace suits read-only work in a read-only `harness_mode`, a harness that writes needs its project listed (`agentos config set acp.allowed_cwds '["~/Code/my-app"]'` replaces the whole list) or `worktree: true`. A repository can prepare each new worktree with `.agentos/worktree.toml` (`include` copies ignored, untracked files such as `.env`; `shared_dirs` links ignored directories such as `node_modules`; `setup` runs a command in the worktree before the harness starts; the repository wrote it, so it always needs the owner's approval (tool `worktree_setup`, bound to the base commit and the bytes `include` copied in; the card lists `include` and `shared_dirs`) unless the mode is Bypass, the approval queue is on auto-approve or a scheduled job's harness grant is approve-all, and an approved setup runs on the host like any approved command; `setup_timeout_s`, default 600) or a `.worktreeinclude` path list, both read from the repository's main checkout, found on disk (the nearest directory at or above `cwd` holding the repository's real `.git` directory; never git config, never a worktree, even when `cwd` is a managed worktree; when that checkout cannot be found (a linked worktree outside it, a submodule, a `--separate-git-dir` repository) or is outside the allowed directories the worktree is left unprepared and the spawn result says so in `worktree.preparation_skipped`); when the setup needs approval the spawn returns `approval_required` and is retried with the same `worktree_name` plus `setup_approval_id` (docs/acp-agents.md#preparing-a-worktree). A finished `oneshot` child still takes `sessions_send` follow-ups (its harness session is resumed); only `acp close` / `subagents kill` end it. Gateway RPC: `acp.sessions` (live harnesses with `activity`, `activity_kind`, `turn_tool_calls`), `acp.status {session_key}` (any ACP session: `idle`, `closed`, `last_turn`, ...), `acp.cancel`, `acp.close` |
| `[channels]` | messaging channels (`[[channels.channels]]` entries) |
| `[cli_providers.claude_cli]`, `[cli_providers.codex_cli]` | how the subscription CLI behind `llm.provider = "claude_cli"` / `"codex_cli"` is run: `command` (binary path; empty = `claude` / `codex` on PATH), `extra_args`, `fresh_timeout_s` / `resume_timeout_s` (600; no output for that long fails the request), `tool_wait_timeout_s` (1800; a CLI left waiting on a tool call is stopped), `allow_api_key_env` (default false: the vendor API-key variables are removed so the CLI uses its login), `reseed_max_chars` (12000; history given to a new CLI session) |
| `[auxiliary]` | model for work AgentOS runs itself, not the agent's turn (document analysis, image description): `provider`, `model`, `timeout_seconds`, `[auxiliary.tasks.<task>]`. Empty = reuse `[llm]` |
| `[sessions]` | `auto_title` (name a new session from its first message) and `suggest_next` (after each turn the chat input shows the likely next prompt as grey text; Tab takes it, Enter sends it), each with a `*_timeout_seconds`; both default on and run on the `[auxiliary]` model (`session_title` / `suggest_next` tasks) |
| `[checkpoints]` | pre-change workspace snapshots (shadow git store under `<state>/checkpoints`, needs `git`): `enabled` (default true), `max_files` (20000), `max_total_mb` (512), `max_file_mb` (10), `retention_days` (14), `max_per_workspace` (100), `timeout_seconds` (20); env `AGENTOS_CHECKPOINTS_<KEY>`. A snapshot is taken before the first `write_file`/`edit_file`/`apply_patch` or destructive shell command (`rm`, `mv`, `sed -i`, `>`, `git checkout\|reset\|clean`...) of a turn; a failure never blocks the call |
| `[prompt]` | prompt-layer flags: `platform_hint_enabled`, `env_probe_enabled` (local-toolchain block, names only) |
| `[observability]` | Prometheus metrics (`metrics_enabled`, `metrics_path`), OTLP trace export (`otlp_enabled`, `otlp_endpoint`, `otlp_headers`, `otlp_service_name`), the anonymous opt-in activation ping (`activation_ping`, default off, `DO_NOT_TRACK` wins; see `docs/telemetry.md`), log retention (`log_retention_days`, `log_retention_max_total_mb`, `log_retention_sweep_interval_s`) |
| `[prompt_cache]` | Prompt-cache continuity: `mode` = `auto` (default) \| `on` \| `off`; `ttl` = `5m` (default) \| `1h` — how long Anthropic keeps the cached system prompt and tools (1h writes cost 2x input instead of 1.25x; worth it when a session idles past 5 min). Env overrides: `AGENTOS_CACHE_MODE`, `AGENTOS_CACHE_TTL` (legacy `prompt_cache.enabled` / `AGENTOS_CACHE_ENABLED` deprecated) |
| `[safety]` | Prompt-ingress safety: `wrap_untrusted_workspace` (default true), `injection_scan_mode` (`report` default, `enforce` redacts matched workspace-file content, `off`) |
| `[budgets]` | money spend ceilings (USD): `session_limit`/`session_warn`, `daily_limit`/`daily_warn` (per UTC day, persisted across restarts), and per-key `[budgets.agent_daily_limit]` / `[budgets.channel_daily_limit]` (plus `*_warn`). A turn at or above a hard limit is refused with `budget_exceeded`; a warn threshold raises a one-shot `budget_warning`. Each admitted turn holds `turn_reservation` (default `0.25`, `0` to disable) until it ends so a concurrent fan-out cannot clear one ceiling several times over. Nothing is enforced until a ceiling is set |
| `[usage]` | `quota_defer_pct` (default 90, 0-100; 0 = off): a cron run whose agent is on `claude_cli`/`codex_cli` or whose harness grant names `claude`/`codex` waits for the window's reset while a fresh 5-hour or weekly reading is at or over it (run status `deferred`, summary `deferred: quota (...)`); a stale or missing reading never holds a run. `retention_days` (default 0 = keep for good): older rows of the per-call usage history (`usage.db`) are deleted; budgets are not affected; needs a restart. Both owner-only (agents and unbound connections are refused) |
| `[compaction]`, `[agent_token_saving]`, `[task_runtime]`, `[subagents]` | context compaction, tool-result projection, concurrency. `[compaction] history_tool_result_max_chars` caps a finished turn's tool results / tool-call arguments for later turns (head/tail + store handle; `0` default = 2% of the context window, clamped 4k-12k chars); `[compaction] summary_timeout_seconds` (default 45) bounds the in-turn summary, which runs on the auxiliary `compaction` task (cheapest text tier unless `[auxiliary.tasks.compaction]` says otherwise); `[compaction] proactive` (default true) compacts a session in the background between turns once its history reaches `[compaction] proactive_ratio` (default 0.70) of the trigger, after the session has been idle `[compaction] proactive_idle_seconds` (default 20; doubled per session up to 300 after a turn cancels a running summary; `0` = at once); `[compaction] estimate_calibration` (default true) scales the trigger's size estimate by the input tokens providers report; `[task_runtime] concurrent_turn_setup` (default true) runs the independent reads before a turn's first model request concurrently, `false` restores the serial order; `[task_runtime] turn_cancel_grace_seconds` (default 5; `0` = at once) is how long a stopped turn that is streaming or between steps gets to end on its own before its task is cancelled (a turn running tools is cancelled at once; a second stop cancels at once); `[subagents] max_concurrent_children` (default 2; `0` = no per-parent limit; an agent's own `subagents.max_concurrent_children` wins) caps how many children of one parent session run at once, the rest wait in spawn order; `[task_runtime] max_nested_concurrency` (default = `max_concurrency`) sizes the nested pool, slots only child runs use on top of `max_concurrency` (a child of a running parent turn takes one first, other children when the shared slots open to them are taken), so turns holding a slot never exceed `max_concurrency + max_nested_concurrency` (a turn blocked in `sessions_yield` with a `session_key` gives its slot back while it waits and takes one back first when the wait ends); `[subagents] subagent_reserved_slots` (default 2, at most `max_concurrency - 1`) shared slots are never taken by children, so a user's message does not wait behind them. These four are read at gateway start (restart after a change). `[subagents] max_retries` (default 3, owner-only) caps one chain of `sessions_spawn(retry_of=<child key>)`: the next attempt of a child in a new session, same agent and harness (an ACP child reuses its managed worktree), only from the session that spawned it; the replaced attempt refuses messages from the moment the retry is claimed (`was replaced by a retry`, until a failed spawn makes it current again) and is closed once the retry starts and its late completion is ignored; refusals are `RETRY_REFUSED` / `RETRY_LIMIT_REACHED`. Completions carry `outcome` (`succeeded` = did the work, `failed` = could not), `attempt_id` and `attempt`. A subagent (team specialists included) has `set_status(note, phase)` (`working`/`blocked`/`in_review`/`done`, one line of at most 280 characters, at most one write per 10 s, the latest wins): a progress note shown as plain text in the session tree and child rows and returned as `status_note` by `sessions.list`/`sessions.children`; it never wakes the parent and never enters a transcript. A team coordinator has `team_approvals` (`list` its own specialists' waiting permission prompts, `deny` one with a required reason; never `approve`, never another team's or the owner's prompts, nor one a turn the owner typed raised). The owner can deny with `reason` (`exec.approval.resolve` / `POST /api/approvals/resolve`); the agent reads `Denied by owner: "<reason>"` / `Denied by coordinator: "<reason>"` in the denied call's result, never as a message (a reason that says "denied by" or starts "approved by"/"allowed by", in any spelling, is refused). The first answer to a prompt stands: the same answer again is a no-op, the other is `approval.answer_conflict` |

Slack native commands auto-sync when a Slack channel entry provides `app_id`,
`manifest_token` (an app configuration access token), and `command_request_url`;
otherwise export them with `agentos channels native-commands slack --request-url …`.

## Common operations (verified recipes)

### Change the model/provider (persistently)

```sh
agentos providers configure openrouter -m anthropic/claude-sonnet-4   # provider + model in one step
agentos providers configure claude_cli -m sonnet                      # Claude Code CLI on the user's subscription, no key
agentos providers configure codex_cli -m gpt-6.2-sol                  # Codex CLI on the user's ChatGPT subscription, no key
agentos config set llm.model "anthropic/claude-sonnet-4"              # just the model key
agentos configure                                                     # interactive wizard
agentos gateway restart                                               # apply to a running gateway
```

### Enable X (Twitter) search

`x_search` searches X posts through xAI and returns a synthesized answer with
citations. It is **hidden from your own tool list until a credential resolves**,
so if you cannot see it, that is why — say so and offer one of these:

```sh
agentos auth status                       # login stored? which account, how much quota used?
agentos configure x-search --api-key-env XAI_API_KEY   # or use an xAI API key
```

A subscription login is preferred over a key when both exist. The Web UI has
the same controls under Settings › Search. Billing goes to the user's xAI account
and does not appear in `agentos cost`.

### Sign the user in to xAI (SuperGrok / X Premium+) from a conversation

Enables `x_search` without an API key. Never run the plain `agentos auth login
xai`: it blocks polling for up to 30 minutes and will hit the tool timeout
before the user can approve. Use the split form.

```sh
agentos auth login xai --no-wait --json 2>/dev/null   # -> loginId, verificationUri, userCode
```

**Keep the `2>/dev/null`.** Every `agentos` invocation writes startup logs to
stderr, and merged into the result they bury the one line that matters — the
JSON. With stderr dropped the output is a single object you can read reliably.

Give the user the `verificationUri` and the `userCode`, then **wait for them to
say they have approved it**. Do not poll in a loop — approval is human-paced,
and each check costs a turn.

```sh
agentos auth login xai --resume --json 2>/dev/null    # exit 0 done, 3 not yet, 1 failed/expired
agentos auth status --json 2>/dev/null                # confirm; never prints a token
```

`auth status --json` also carries `xai.account` (`subject`, `team_id`, `tier`)
and `xai.quota` (`available`, `plan`, `used_percent`, `period_end`, money in
US cents; `--no-quota` skips that network call). The login lives on the
machine that ran it: a remote gateway's Web UI login is on the gateway host.

Exit 3 means keep waiting, not an error. On exit 1 the code expired — start
over. The user code and link are safe to show in chat; neither works without
the user's own xAI session, and no token ever reaches the conversation.

### Gateway lifecycle

```sh
agentos gateway start          # background; `run` = foreground
agentos gateway start --port 9000   # `run`/`start` share --port/--bind/--listen
agentos gateway status --json  # machine-readable status
agentos gateway api-key laptop # make a key for the OpenAI-compatible /v1 endpoints
agentos gateway stop
```

Default port **18791**, loopback bind. `--listen HOST` overrides
`--bind` (use `--port PORT` to specify port, e.g. `--listen 0.0.0.0 --port 18791`).
`--bind-mode lan|tailnet|loopback|custom` (or `[gateway] bind`) picks a listener
without naming an address; `tailnet` fails rather than fall back to `0.0.0.0`.
`status`/`stop`/`restart` follow the host and mode `start` recorded; `restart`
keeps them. When the gateway
ends before it is ready (port taken, bad config), `start` exits 1 at once with
`GATEWAY_EXITED`, the reason and the log's path.
`gateway status` (and `--json`) reports **both**
the installed CLI version (`cliVersion`) and the running gateway's version
(`gatewayVersion`); a `versionMismatch` diagnostic means the gateway is running
old code — restart it.

`gateway status --json` also carries `drain_budget_ms`, `active_turns` and
`runtime.state` (`starting` / `ready` / `draining` / `safe_mode`, with
`runtime.failing`); the top-level `state` is the process state. The same
readiness is `GET /ready` (`503` while starting or draining); `GET /startupz`
is `200` once channels and the router preload settled.

To keep the gateway running across crashes and reboots:

```sh
agentos gateway install --port 18791   # macOS LaunchAgent / Linux systemd user unit
agentos gateway status --deep          # service installed? loaded?
agentos gateway uninstall
```

`install` refuses when a different unit with the same name exists (uninstall
first) and is a no-op for the same unit. A gateway that crashed three times in
five minutes boots in **safe mode**: the control plane works, but channels,
cron and heartbeat are held back; `/ready` says `state: "safe_mode"` and
`agentos doctor` shows a `gateway.safe_mode` finding. It clears by itself
after five quiet minutes; `agentos channels start --yes` leaves it at once
(`agentos channels start NAME --yes` starts one channel to find the bad one).
After a laptop sleep the gateway restarts idle channels itself (a restart
that fails is retried with backoff), and a 5-minute health sweep restarts
`disconnected`, `stuck`, `start_failed` and `stale-socket` channels — never
`terminal` (bad credentials) or `blocked` ones. `gateway stop` does not stop
a service-run gateway: it names the `launchctl bootout` / `systemctl --user
stop` command or `gateway uninstall`.

`agentos gateway restart` restarts a gateway started by `gateway start`
(stop, then start) and restarts any other healthy gateway (desktop app,
launchd, systemd, a terminal `gateway run`) **in place**: the gateway drains
its active turns and re-executes itself under the same pid, so every launcher
keeps tracking it. `--force` cancels the active turns instead. Not on Windows.
The same restart is `/restart [force]` in the web console and the desktop app
(the gateway owner, always), and from a paired channel or the agent's `gateway` tool
only when `[gateway_control] chat_restart = true` (default `false`; takes
effect after one restart; owner-only — an agent cannot set it). The gateway posts "Gateway restarted" back into
the chat that asked once it is up again.

A turn a restart or crash cut short is resumed after boot (not cron,
heartbeat, subagent or ACP turns, and nothing in safe mode): normally when
the last tool round finished or the message was never answered, with read and
status tools only when its last tool calls have no recorded result (shell,
writes, trading and sends come back with the user's next message). At most
three attempts, 24 h maximum age; then the session gets a note to send a
message. A new message cancels a resume not yet started. A turn that asked
for the restart itself (gateway tool, `agentos gateway restart`, an update) is
never resumed, only noted. `[task_runtime]
resume_interrupted_turns = false` only reports them. Counts are in `/ready`
`turn_recovery`; `agentos doctor` shows `gateway.turn_recovery.not_resumed`.

### Version

`agentos --version` (or `-V`) prints the installed version and exits; it loads
no config and probes nothing, so it is the cheap "is the engine there?" check
(the macOS app runs it at launch). `install.sh --manifest` / `--stage NAME
--json` expose the installer's stages for that app's first-run install.

### Upgrading AgentOS

```sh
agentos upgrade                # snapshot, upgrade, then restart + verify the gateway
agentos upgrade --check        # is a newer release available? changes nothing
agentos upgrade --dry-run      # print the command that would run; touch nothing
agentos upgrade --no-restart   # upgrade only; gateway keeps running OLD code
agentos upgrade --source github            # install the GitHub release wheel
agentos upgrade --verify-data              # quick_check every state database
agentos upgrade --restore-snapshot latest  # put the last snapshot back (gateway stopped)
```

`agentos upgrade` is the primary path: it detects the install method and
installs the **published release** of `use-agent-os[recommended]` (`uv tool
install --force --python <running> …` / `pipx install --force …`) — from PyPI,
or with `--source auto` (default) from the GitHub release wheel when GitHub is
ahead or PyPI is unreachable — then by default restarts the managed gateway and
verifies it reports the new version before declaring success. It finds the
gateway on the port and host it runs on, as `gateway restart` does, and also restarts
one that no longer answers. A gateway running with another `--config` is left alone:
the command prints the `gateway restart --config ...` to run and exits 1 (on Windows
before installing anything). It never installs
from a local checkout — even when the current install came from one — because
only `bash scripts/install_source.sh` rebuilds the React control UI before
installing, and a release wheel already ships a CI-built one. A checkout-backed
install gets an informational note naming that directory and the script; it
never blocks. For pip / editable / portable / unknown installs it prints the
exact manual command and exits non-zero (**exit 3**) rather than faking it. A
portable install (the Windows zip's venv, built without pip) prints `python -m
ensurepip`, then `python -m pip install --upgrade "use-agent-os[recommended]"`,
as two lines to run in order. A failed, unverifiable or data-check-failed
upgrade is **exit 1**. Flags: `--timeout`
(subprocess bound, default 600s; kills the process group on timeout),
`--no-snapshot`, `--config`, `--json` (adds `source`, `snapshot`, `data`,
`sourceDirectory`).

Before installing, `config.toml`, `auth.json`, `skills-lock.json` and every
SQLite file under `~/.agentos/state/` are snapshotted to
`state/snapshots/pre-upgrade-<utc>/` (newest three kept). After the restarted
gateway has run its migrations, every database gets a `PRAGMA quick_check`; on
failure the managed gateway is stopped, the snapshot restored and the gateway
started again. The web console's update notice (and Settings › Updates) has an
**Update now** that, after a preflight, runs the same command as
a detached job via the `updates.apply` / `updates.status` RPCs; the macOS app
runs it with `--no-restart` and restarts the gateway it spawned.

On Windows the managed gateway is stopped before the installer runs and started
again afterwards — Windows cannot replace files a live process holds open, and
the gateway runs the tool venv's own interpreter (that is the `Access is denied`
on `…\uv\tools\use-agent-os\Scripts`). `--no-restart` opts out and can
therefore still hit the lock. When the installer is refused anyway, the error
names the recovery: stop the gateway, close every other AgentOS process, re-run
the printed command from a fresh terminal, and restore uv's tool bin directory
to PATH with `uv tool update-shell` if `agentos` has gone missing.

Commands that reach the gateway compare CLI and gateway versions: a gateway
**older** than the CLI warns (post-upgrade, before restart); a gateway
**newer** than the CLI is *refused* (schema-corruption risk) unless
`AGENTOS_ALLOW_VERSION_SKEW=1`. On gateway-connected commands the CLI also
prints a once-per-24h "new release available" notice on stderr (TTY only, not
in CI); silence it with `updates.notify = false` or `AGENTOS_NO_UPDATE_NOTICE=1`.

**Public / LAN bind (security-gated):** with `auth.mode = "none"` the
gateway *refuses* non-loopback binds by design. The right fix is enabling
auth, not bypassing the guard:

```sh
agentos config set auth.mode token --config ~/.agentos/config.toml
agentos config set auth.token "<long random secret>" --config ~/.agentos/config.toml
agentos gateway restart
```

Without `--config`, `config set` writes the file the gateway loads
(`AGENTOS_GATEWAY_CONFIG_PATH`, else `agentos.toml` in the current directory,
else `<state dir>/config.toml`) and prints its path, then says whether a
restart is needed; an owner-only key set while the gateway runs is held until
`agentos config reload` from the user's own terminal. These are the user's
commands: `auth` is owner-only, and the active config file (and
`<state dir>/wallets`, and the trading ledger `<state dir>/state/trading.sqlite`)
is a sensitive path an agent's shell and file tools
cannot read or write — ask the user to run them. Unauthenticated
non-loopback Control is unsupported. A VPN or firewall does
not replace the AgentOS Control token; the one alternative is
`auth.mode = "trusted-proxy"` with `auth.trusted_proxy` naming a reverse proxy
that authenticates users itself (only that peer is admitted). Behind a reverse
proxy on another browser origin, also set `control_ui.allowed_origins`. To
reach a gateway from another machine without opening a port, keep it on
loopback and tunnel in: `ssh -N -L 18791:127.0.0.1:18791 user@host`, or
`tailscale serve --bg --https=443 http://127.0.0.1:18791` plus the `.ts.net`
origin in `control_ui.allowed_origins` (full guide: `docs/remote-access.md`).
Behind a proxy on the same host (Tailscale Serve, Caddy) every client looks
like loopback, which is exempt from the failed-token lockout: also set
`auth.trusted_proxy` to the proxy (`127.0.0.1`) or
`auth.rate_limit.exempt_loopback = false`. `agentos doctor` reports risky
exposure (`gateway.bind_no_auth`, `gateway.allowed_origins_wildcard`,
`gateway.cors_wildcard_with_credentials`, `gateway.trusted_proxy_unset`,
`gateway.auth_rate_limit_off`,
`gateway.rate_limit_loopback_exempt_behind_proxy`, `gateway.token_short`) with a
fix for each; it presents `AGENTOS_GATEWAY_TOKEN` / `auth.token` / `--token`
and falls back to checking the config file when no gateway answers.

### Skills

```sh
agentos skills list                    # installed, per layer
agentos skills search <query>
agentos skills install <name>                    # from ClawHub (default source)
agentos skills install owner/repo:path -s github # from a GitHub repo/URL
agentos skills install <bankr-skill-url> -s bankr # from Bankr (repo or bankr.bot URL)
agentos skills install <aeon-skill-url> -s aeon   # from Aeon (aeonfun/diel-cloud skills/<slug>)
agentos skills tap add owner/repo      # register a GitHub repo as a skill source
agentos skills tap list
agentos skills tap remove owner/repo
agentos skills update
agentos skills uninstall <name>
agentos skills learned                 # changes the background learning review proposed
agentos skills learned apply <id>      # apply a draft (previous version kept)
agentos skills learned undo <id>       # revert an applied one
agentos skills learned preferences     # opt-in repeated-preference learning: status + suggestions
agentos skills learned preferences show|edit --variant|dismiss|revoke <id>
agentos skills learned preferences export <id> [-o draft.md]   # inert workflow skill draft
agentos skills learned preferences export <id> --portable [-o file.md]   # accepted workflow, name+description only
agentos skills learned preferences disable | clear   # stop applying / delete all its state
agentos skills stale                   # local skills unused past [learning.curator] stale_days
agentos skills archive <name>          # reversible move to <state>/skills-archive
agentos skills restore <name>
agentos skills pin <name> [--unpin]    # never archive this skill
```

Background learning review: `[learning] mode = "off" | "propose" | "auto"`
(default `propose`: drafts only, nothing is written until you `apply`).
`review_interval_turns` (10) and `review_interval_tool_iterations` (15) set when
it runs; `[learning.curator]` (`enabled`, `stale_days` 30, `interval_hours` 24)
archives local skills nobody has used. Bundled skills, pinned skills and skills
named in a cron job are never archived.

Preference learning (`agentos skills learned preferences`) is separate. It is
off by default and makes no model call. Once the owner turns it on, it counts a
fixed VI/EN catalog (review before merge, concise or bullet reports, reply
language) in the owner's own typed turns only. After 3 separate conversations
it suggests one; nothing applies until the owner accepts it. An accepted one
appears as the `## Owner Preferences` system-prompt section, only in the owner's
private sessions and only while learning is on (re-enabling applies earlier
accepted ones again). `enable`, `accept`, `edit` and
`clear` refuse to run from inside an agent turn, so tell the owner the command instead
of running it. State: `<state>/learning/preferences.json`.

It also reads the owner's requests as ordered actions from a fixed VI/EN list
(e.g. `delegate:code > review:result > feedback:result`). From those it
suggests three kinds of item:

- **`behavior`**: a single recurring action.
- **`workflow`**: 2 to 4 actions in order, with a skill draft.
- **`correction`**: a different choice repeated after one was accepted. It
  replaces the accepted item only when the owner accepts it.

`export` only prints or writes the draft (with `disable-model-invocation: true`).
It never installs it, and neither should you, unless the owner asks.
`export --portable` (accepted workflows only; pending ones are refused) drops
that guard for validators that reject it: frontmatter is only `name` and
`description`, and a hand-installed copy may be invoked automatically. It never
overwrites a file or writes a `SKILL.md`. The console
uses the owner-only RPCs `learning.preferences.list` and
`learning.preferences.update`. An agent's connection is refused
(`learning.operator_required`).

**Before concluding a skill is missing, run `skill_list`.** A skill that
declares `requires` is dropped from your prompt until its binary and variables
are present, so an installed-but-unconfigured skill and a skill that was never
installed look identical from inside a turn. `skill_list` shows both, and marks
the first `[unavailable]` with what it is missing and the command that fixes
it. Reporting that is the answer to "install X" when X is already here — an
install would not have helped.

**Never install a hub skill over a bundled one.** Layer precedence means the
managed copy wins, so the built-in stops running everywhere while its files sit
untouched on disk — nothing in the session would show the swap. The installer
refuses this and says so; only pass `force` after the gateway owner has confirmed
they want the hub version instead of the shipped one. `skill_search_community`
answers with an `installed_match` block when the query names a skill this
machine already has, for the same reason.

**An install can be refused for security, and `force` is not a retry.** Three
checks run on a hub skill: the registry's own verdict, the built-in scan, and
the owner's `[skills.install_policy]` command when one is configured. A
refusal whose result carries `overridable: true` (registry `suspicious`, scan
`dangerous`, policy `warn`) may be forced, but only after you have shown the
gateway owner the reason and they have said to go ahead. A registry `malicious`
verdict and a policy `block` cannot be forced; report them and stop. A policy
that is enabled but broken refuses every install — that is the owner's
setting working, so fix the `command`, do not turn the policy off.

Three separate facts describe a skill; do not use one to answer another.

**Layer — where the files are.** Name-collision precedence, later overrides
earlier: `extra` (config dirs) → `bundled` (shipped) → `managed`
(`~/.agentos/skills`, where installs land) → `personal` (`~/.agents/skills`)
→ `project` (`<workspace>/.agents/skills`) → `workspace`
(`<workspace>/skills`). Layer is also the tiebreak when the prompt budget
forces a cut: shipped skills go first, the owner's own skills go last.

The `.agents/skills` layers are shared with other agents (Codex, Cursor, and
anything else using that convention). Skills they add or remove take effect on
the next turn — the loader re-checks the directories rather than trusting a
cache — so do not tell the user to restart the gateway to pick one up, and
do not assume `agentos skills install` is the only way a skill got there. A
`.agents/skills` skill also outranks a bundled or hub-installed one of the
same name.

**Acquisition — how it got there.** `shipped` (ships with the wheel),
`hub` (fetched by `agentos skills install`, has a lockfile entry), or `local`
(a directory someone put there). `agentos skills list --json` reports it under
`acquisition`, together with `source_id`, `author`, `identifier`, `version`,
`installed_at`, and two booleans: `removable` and `updatable`. `author` is the
credit the catalog row carried (e.g. `@igoryuzo`) — untrusted free text, not a
brand, and empty only when it would merely repeat the resolved publisher. Trust those
booleans rather than inferring from the layer — a hub install whose recorded
path no longer matches the configured `skills.managed_dir` reports
`removable: false` (AgentOS will not delete files it cannot prove it owns)
while `updatable` stays true, because an update re-fetches by identifier.

**Publisher — whose name is on it.** `agentos skills list --json` reports
`publisher` as `{id, name, url, logo}`, empty strings when unbranded.
The id is *allowlisted server-side*: a `SKILL.md` or a hub catalog can only
select from the recognized set, never describe a publisher of its own. Only a
`bundled` manifest may select an id for itself; an installed skill is branded
by the hub catalog row it came from, so a directory added by hand is always
unbranded. Treat a non-empty `publisher.id` as the only signal of a partner
skill; never infer one from a name or a homepage URL.

Provenance (`origin`, `license`, `upstream_url`) is a fourth, independent
fact — where the text came from and under what licence. A skill can be
AgentOS-original text published by a partner, or upstream text with no
publisher at all.

**Status — can it run.** `skills.list` reports `status` as `ready`,
`needs_setup`, or `not_declared`, plus a `disabled` boolean and a
`status_detail` line. `ready` and `not_declared` both mean the skill runs —
the first declared requirements and meets them, the second declared none to
check — so the Web UI counts them together as **Ready**. `needs_setup` covers
a missing binary, a missing or **blank** required env var (`export KEY=` does
not count as configured), a wrong OS, and a config-disabled skill; read
`disabled` to tell the last one apart, because it is the only one no install
will fix.

**Availability — whether the agent is being offered it right now.** This is
not the same as installed or eligible. `skills.list` over the gateway, and the
agent's own `skill_list` tool, report `availability: {offered, reason, detail}`
with `reason` one of:

| `reason` | Means |
| --- | --- |
| `""` | offered (`offered: true`) |
| `model_invocation_disabled` | the manifest sets `disable-model-invocation`; only a person can run it |
| `ineligible` | a required binary, env var, or OS is missing, or the skill is disabled in config |
| `tool_gate` | its `requires_tools` are not enabled in this session |
| `fallback_superseded` | it is a fallback for a tool the session already has natively |
| `not_retrieved` | `skills.filter_enabled` is on and this message did not match |
| `prompt_budget` | it is ready, but the skills block hit `max_skills_prompt_chars` |

All of these reach a `skills.list` row except `not_retrieved`, which ranks
against one message's wording and so only exists inside a turn. Do not tell the
user to look for it in Settings › Skills — read it from the decision log.

`agentos skills list --json` omits `availability` entirely: a CLI process has
no chat session and no tool surface, so it cannot answer. An absent key means
"not computed", never "not offered".

### One-shot automation

```sh
agentos agent -m "summarize README.md" --model gpt-5.4-mini --timeout 120
agentos agent --json -m "Return a machine-readable summary"
agentos agent --workspace /path --workspace-strict -m "Inspect this repo"
agentos agent --permissions auto -m "Fix the failing test"
```

`--permissions ask|auto|bypass` picks the run's permission mode (default
`AGENTOS_AGENT_PERMISSIONS`, then `permissions.mode`; `on` is accepted as `ask`,
`full` as `bypass`; the deprecated `off`/`restricted` still mean no host shell,
under the sandbox when it is on, and are not modes). `--permissions bypass` now means the new
Bypass (nothing asks except moving money); it used to mean what is now `auto`.
The run is unattended unless `--interactive` is passed, so a call its mode asks
about fails instead of waiting. For the owner's own run, reads outside the
workspace are allowed unless `--workspace-strict` is passed.

Bounding flags: `--timeout` (wall-clock seconds), `--max-iterations`,
`--iteration-timeout-seconds`, `--tool-timeout-seconds`, `--request-timeout-seconds`;
containment: `--workspace-strict` (reads), `--workspace-lockdown` (writes),
`--scratch-dir`; execution control: `--file`/`-f`, `--unattended`/`--interactive`,
`--stateless`/`--clean-room`, `--stateless-keep-project-rules`, `--no-memory-capture`,
`--session-id`.

### Image Flows

The user builds flows in the desktop app (Flows); the gateway stores and
runs them. To run one for the user, prefer the tools: `flow_list` (ids,
names, public inputs and their current values), then `flow_run` with the
flow id or exact name and only the public inputs you change. Both are
deferred: load them with `tool_search` ("flow"). A one-off picture from a
prompt is `image_generate`, not a flow. `flow_run` estimates first: above
`[flows].agent_cost_limit_usd` (default $0.50), or when the cost is unknown,
it waits for the user's approval; it posts the saved images and a run card
to the chat itself, so do not `publish_artifact` them. To post what a flow
already made (for example a run from the editor), call `flow_publish` (free, no
new run) instead of copying files: the flows `media/` store holds two blobs for
each saved picture. If the user declines,
stop: do not retry with fewer images, other inputs, a cheaper model, another
flow or `image_generate`; for 30 minutes any run of that flow asks them
again. When `image_generate` is unavailable, an image request can still be met
by running a fitting flow; if none fits, build one (below) and offer to run
it (never fake it with an SVG). The tools are hidden
when flows are off or no image model has a key; `agentos flows models`
names the missing key.

```sh
agentos flows list --json                             # read-only, fine from an agent's shell
agentos flows show "Lighthouse study"                 # public inputs (--input names)
agentos flows runs --json                             # recent runs and their status
```

`agentos flows run` / `stop` are the user's commands; from an agent's shell
they fail with `flows.operator_required`. Contract: `docs/flows.md`.

**Building and editing flows.** You can create and change the user's flows
yourself with `flow_get`, `flow_create` and `flow_update` (deferred; load
them with `tool_search`, e.g. "create flow"). Authoring is free and needs no
approval; only `flow_run` spends. There is no delete tool, and every save
keeps a revision the user can restore in the editor (Version history).

1. `flow_get` with no argument: node types (inputs, widgets, options,
   defaults, outputs), image models (`available`, `ops.edit`, `max_images`,
   ratios, prices) and the spec format. Pick an available model that can do
   the job: `ops.edit` when images are linked into an image node.
2. If the user names a flow or means one they have, call `flow_get(flow)`
   right before editing, change only what the user asked for in the spec it
   returns (never rebuild it from memory: the user may have edited or
   restored it), and send the whole spec back with `flow_update(flow, spec,
   base_rev=<the rev flow_get returned>)`. If the flow changed meanwhile,
   nothing is saved and you are told what changed: `flow_get` again and
   re-apply just your change. Do not create a copy. Otherwise `flow_create`.
3. The spec: `nodes` (`id`, `type`, optional `title`, `values`), `links` as
   `["node.output", "node.input"]`, `inputs` naming what `flow_run` may
   override. No positions needed. A `load_image` takes
   `{"attachment": "latest"}` (the image the user attached in this chat; `"2"`
   is the one before, or use its file name), `{"attachment": "<artifact_id>"}`
   (an image from an earlier tool result in this chat) or
   `{"path": "<file in your workspace>"}`; nothing outside the workspace.
   Never search the disk or copy files to find the user's images; if one
   cannot be found, ask the user to attach it again. On an image node,
   `variation: "new"` calls the model every run and `"keep"` only reuses the
   cached result of the same inputs (no new image); neither makes an image
   resemble an earlier one: link that image into `images` instead.
4. A spec that does not validate is not saved: the result lists the problems
   per node; fix them and call again.
5. Say in a sentence what the flow does and offer to run it. Call `flow_run`
   right away only if the user asked for the image now.

Worked example: "make an infographic about AgentOS in the style of this
image" (the user attached a reference). Style reference + content text into
one edit call on GPT Image 2, then Save:

```json
{
  "name": "AgentOS infographic",
  "nodes": [
    {"id": "ref", "type": "load_image", "title": "Style reference",
     "values": {"image": {"attachment": "latest"}}},
    {"id": "content", "type": "text", "title": "Content",
     "values": {"text": "An infographic in the style of the reference image: AgentOS, a local agent runtime. Three panels: one gateway, many channels; a router that picks the cheapest capable model; a sandbox around every tool. Keep the reference's palette, typography and layout."}},
    {"id": "gen", "type": "image",
     "values": {"model": "surplus/gpt-image-2", "aspect": "21:9", "quality": "high", "count": 1}},
    {"id": "out", "type": "save"}
  ],
  "links": [["ref.image", "gen.images"], ["content.text", "gen.prompt"], ["gen.image", "out.images"]],
  "inputs": {"content": "content.text"}
}
```

`flow_create` returns the flow id, the estimate per run and a card in the
chat; the user can then ask for "the same for our pricing page" and you run it
with `flow_run(flow, inputs={"content": "..."})`. A one-off variant ("this
time 4 images, 16:9") is `flow_run(flow, overrides={"gen": {"count": 4,
"aspect": "16:9"}})`: it changes that run only and is cost-gated on its own
estimate; do not save it into the flow. `count` is at most 4 per image node:
for "6 images", run twice (each run is cost-gated) or ask whether 4 will do.

### Setting up agents and routes from chat (`propose_setup`)

When the user asks in prose for a team, an agent, a route or a permission change, you do
not run `agentos agents ...` (those exit 2 from an agent's session) and you do not edit
config. You call the `propose_setup` tool (one `tool_search` away) **once** with the whole
plan. The gateway decides what happens next, not you: when the user asked for it themself in
their own chat and this session has full access, it is **applied at once**; otherwise it is
filed and waits for the user's approval. The tool's reply says which (`status: "applied"` or
`"pending"`); read it and report only that.

1. **Ask first for what is missing**, with `ask_user`: which chat (the id), which team, which
   agent. Never guess a chat id or an agent id.
2. **One call for the whole plan.** A team plus its routes is one proposal, not two. Up to 10
   typed changes; each is applied together or not at all. A `team.create` with up to 12 custom
   `roles` counts as one change. Its coordinator runs all its specialists at once (up to the
   gateway's cap; the card says when the cap bounds it), so you need no `agent.set` for that.
3. **Use only the typed ops**: `agent.create`, `team.create` (the preset, or custom `roles`
   with `id`, `name`, `description`, `persona`, `instructions`, `skills`, `model`, `avatar`),
   `binding.add`, `binding.remove`, `agent.set`, `session_access.set`, `agent.persona.set`
   (an existing agent's `persona`, `instructions`, `name`, `avatar`; set `overwrite: true`
   only when the user wants files already there replaced). There is no op for tools, models'
   endpoints, budgets or secrets; do not look for one. Persona and instructions are at most
   8 KB each and must hold no credential; take skill names from `agentos skills list`.
4. **When the reply says `applied`**, the change is made. Say so in one or two sentences: the
   key changes (the reply lists them), whether a gateway restart is needed (`restart_required`),
   and that they can undo it (the Undo button on the card, or ask you). Do not repeat the whole
   diff, and do not ask them to approve anything. To undo, call `propose_setup` again with only
   `undo` set to that `proposal_id`; the reply says whether it was undone or is waiting. An undo
   refused because the config changed since says which paths: tell the user, do not retry.
   Removing a team keeps its workspace folders on disk; say so.
   **When the reply says `pending`**, tell the user where to approve it. The tool's reply says where: the approval card in
   the AgentOS console or desktop app, and, when the owner set approvers for a chat channel,
   a card with Approve / Deny buttons in their **direct message** with the bot. Say the proposal
   id and what it changes. Never ask them to reply "yes" to you: a reply to you approves nothing,
   and neither does anything you write. Channels without buttons (email) approve with
   `/approve-setup <id> <code>` in a direct message, with a code the console shows once.
   When the reply says `console_only`, the proposal changes your own access, routing or
   persona, changes the persona files of an agent that already existed, or widens session access: tell the
   user to approve it in the console; no chat can.
5. **Never call a pending proposal done.** Its outcome comes back to this chat as an "AgentOS
   notice". Until it does, say the proposal is waiting (it expires after 30 minutes) and say why
   it is waiting (`waiting_because`). If it is denied or expires, file a new one only if the user
   asks again.

The `summary` is one sentence the user reads, quoted as untrusted text on the card: it is not what
gets applied. The typed changes are.

Worked examples. Each is the full argument object of one `propose_setup` call. Ids in the
examples (`-1001234567890`, `U0123ABCD`, `editorial-*`) are placeholders: use the user's own,
and check an existing agent's id with `agentos agents list`.

**"Set up a research team and route my Telegram work group to it."** Ask for the group id, then:

```json
{
  "summary": "Set up a research team and route the Telegram work group to its coordinator",
  "changes": [
    {"op": "team.create", "prefix": "research"},
    {
      "op": "binding.add",
      "agent_id": "research-coordinator",
      "match": {"channel": "telegram", "peer_kind": "group", "peer_id": "-1001234567890"}
    }
  ]
}
```

A `prefix` is at most 40 characters and each resulting id at most 64.

**"Set up a marketing company: a CMO with a researcher, content writer, designer, SEO and a
reviewer."** One change creates the whole team; the CMO may hand work to every other role.
Ask for anything missing (a model, the skills), then:

```json
{
  "summary": "Create a marketing team led by a CMO with five specialists",
  "changes": [
    {
      "op": "team.create",
      "prefix": "mkt",
      "roles": [
        {"id": "cmo", "name": "CMO", "avatar": "📣",
         "description": "Owns the plan and hands out the work",
         "persona": "You are the CMO. Brand-first and decisive; you say no to vague briefs."},
        {"id": "researcher", "name": "Market researcher", "skills": ["web-research"]},
        {"id": "content", "name": "Content writer",
         "instructions": "Write in plain English. Every claim cites a source."},
        {"id": "designer", "name": "Designer", "avatar": "🎨"},
        {"id": "seo", "name": "SEO", "skills": ["seo-audit"]},
        {"id": "reviewer", "name": "Reviewer", "persona": "A careful editor who checks every claim."}
      ]
    }
  ]
}
```

To change an existing agent's persona ("make the ops agent sound friendlier"), file one
`{"op": "agent.persona.set", "agent_id": "ops", "persona": "...", "overwrite": true}`: it
rewrites `SOUL.md`; without `overwrite` an existing file is refused. `name` and `avatar` change only
those lines of `IDENTITY.md` (the name the agent goes by, not its label in the agent list).
Changing the files of an agent that already existed (yours included), with or without
`overwrite`, is decided only in the console; only agents created in the same proposal can be
approved from a chat. A
persona-only proposal has no Undo: to go back, file the old text again. `main` cannot be
changed this way.

**"Give the writer only the docs skills."** Take the skill names from `agentos skills list`;
`skills: []` would mean none and `null` all.

```json
{
  "summary": "Limit the editorial writer to the docx and summarize skills",
  "changes": [
    {"op": "agent.set", "agent_id": "editorial-writer", "skills": ["docx", "summarize"]}
  ]
}
```

**"Let the coordinator delegate to the reviewer."**

```json
{
  "summary": "Let the editorial coordinator hand work to the editorial reviewer",
  "changes": [
    {
      "op": "agent.set",
      "agent_id": "editorial-coordinator",
      "allow_agents": ["editorial-reviewer"],
      "delegation_mode": "prefer"
    }
  ]
}
```

**"Add an ops agent that answers my Slack DMs."**

```json
{
  "summary": "Create an ops agent and route the user's Slack direct messages to it",
  "changes": [
    {"op": "agent.create", "agent_id": "ops", "name": "Ops", "description": "operations helper"},
    {
      "op": "binding.add",
      "agent_id": "ops",
      "match": {"channel": "slack", "peer_kind": "direct", "peer_id": "U0123ABCD"}
    }
  ]
}
```

**"Send my Telegram group to the writer instead of the coordinator."** A move is a remove and an
add of the same match.

```json
{
  "summary": "Route the Telegram work group to the editorial writer instead of the coordinator",
  "changes": [
    {
      "op": "binding.remove",
      "match": {"channel": "telegram", "peer_kind": "group", "peer_id": "-100222"}
    },
    {
      "op": "binding.add",
      "agent_id": "editorial-writer",
      "match": {"channel": "telegram", "peer_kind": "group", "peer_id": "-100222"}
    }
  ]
}
```

**"Only let each agent see its own sessions."**

```json
{
  "summary": "Make each agent see only its own sessions",
  "changes": [{"op": "session_access.set", "visibility": "self"}]
}
```

After any of these, answer along the lines of: "I filed proposal sp_… : <what it changes>. It is
waiting for you: approve it in the AgentOS console, or in the direct message the bot sent you.
Nothing changes until then."

For the gateway owner: `setup_approvers` on a channel entry (a list of platform user ids, empty by default)
turns on Approve / Deny cards in those users' direct messages on Telegram, Slack and Discord,
and makes such a user's direct message count as the owner's own (`permissions.owner_dm_mode`,
unset by default: the DM follows `permissions.mode`, never above `auto`): what the mode asks about
asks with buttons in that chat, and `agents_list`, `subagents` and
ACP harnesses work there. In that chat the owner can type `/permissions ask|auto|default|status`
(`/elevated` too; `bypass` is refused in a chat, never above `permissions.mode`; anywhere else it is refused)
or press **Allow for this session** on a prompt to set the session to `auto` until `/new` or `/reset`. Groups, other senders, merged batches, email and queued or woken turns
are unchanged. From that chat the `cron` tool may also schedule a team job: `tool_policy.delegation`
and `agent_id` (another configured agent, run isolated, delivered back to that DM; the run loads
that agent's `SOUL.md`/`IDENTITY.md`, never `USER.md`, and uses its `subagents.max_concurrent_children`;
the `add` result names `agent_id` and `delegation`); a mode only as
`elevated: "bypass"` (the stored word for `auto`) and only when the DM itself runs at `auto`
(`permissions.mode` `auto` or `bypass`, or an older `owner_dm_mode = "bypass"`; re-capped at every
run, so when the DM runs at `ask` the job has no shell and a warned command is refused; a
session's `/permissions` grant never raises it);
scripts stay console-only, `tool_policy.requester`
is never accepted from a chat, and that DM runs a console job only if it would not run above the
DM's own reach (this check counts a plain one as running at `cron_default_mode`). A turn that DM only
queued or woke keeps the chat rules, and no other chat may pass `agent_id`.
A subagent in a chain the owner started themself (console, or that DM), at any depth, keeps four
tools every other subagent is denied, each held to its own chain: `cron` (grants only as far as
that root could give: from a console chain `delegation`, `elevated: "bypass"` and `acp` in any
mode but `ask`; from a DM chain the DM's caps above; never for a subagent that is sandboxed,
locked down or without `exec_command` / `write_file`; it reads its agent's jobs and changes, runs
or removes only those its agent's subagents or a session it started created, shown as
`requested_by_agent`; its jobs run isolated and report to that DM or, for a console chain, only to
the run history; `agent_id` only for an agent it may delegate to; scripts, `delivery.mode =
"channel"`, a bound session and `elevated: "full"` stay the owner's own turn's), `subagents` (list,
steer, kill the sessions it started and the ones they started), `agents_list`, and `acp` (only the
harness sessions its own chain started; no `doctor`). Such a subagent also runs at the permission
mode of the turn that started its chain (never `bypass`: that is passed on as `auto`): in `auto` its
file writes outside its own workspace, `apply_patch` into the workspace of the agent that started
the chain, and ordinary commands (`pip install`) run without asking; what the mode asks about (in
`auto` a command that cannot be undone or a secret file, in `ask` every file change and command) asks the owner in
the approval queue, and in that DM (Approve / Deny) for a DM chain, and waits for the answer. The
subagent of a scheduled job with a mode runs at the job's mode while the run lasts. A
chain a stranger, a scheduled job, an API
request or an agent's connection started gets none of them; nor does any subagent after a restart.
It is the owner's setting: an agent's config write cannot change it. `agentos doctor` flags an
approver the channel does not admit. Apps decide with `setup.proposals.list|get|approve|deny`
(approve needs the `contentHash` that `get` returned; agent connections are refused) and mint
the email code with `setup.proposals.code` (`id`, `channel`, `approver` when the channel lists
several). A proposal's `requiresConsole` is true when only the console may decide it.

### Day-two operations

```sh
agentos sessions list / show <id>
agentos sessions export <id> --format md --output notes.md   # --format json|md; no --output writes <id>.md
agentos sessions delete <id> -y
# From your own shell these reach only the session you run in and the ones it
# spawned: list shows those, and any other session is refused with FORBIDDEN
# (also `/usage` totals, `agentos cron` jobs and `agentos acp sessions`); a
# session `agentos chat` creates there is filed under yours. Ask the user for the rest.
# Every command that asks first (sessions/agents delete, agents team create,
# env get --reveal / unset, wallet remove, checkpoints restore, cron run|remove,
# channels start|restart|logout, trade ... approve) never reads a piped answer: from a
# script or your shell it exits 2 (CONFIRMATION_REQUIRED) unless you pass -y/--yes
# (agents delete: -f; agents team create: --non-interactive), also with --json
# (except agents team create, which --json alone already runs without asking).
# Label a session so it is findable later; --search matches the name.
agentos sessions rename <id> "api-refactor"   # --clear drops the name
agentos sessions list --search api-refactor
# In chat, /rename does the same. The `session_rename` tool names the session
# the agent is running in — use it when the user just asks in prose.
# Pin a session to the Pinned section at the top of the session list (Web UI
# and desktop app); <id> may be the key, a short id or the session's name.
agentos sessions pin <id>
agentos sessions unpin <id>
# When the user asks in prose ("pin this chat", "unpin the research session"),
# call the `session_pin` tool instead: no arguments pins the current session,
# `session` names another one, `pinned=false` unpins.
# External coding harnesses (Claude Code, Codex, Gemini CLI, ...) over ACP.
# In chat, delegate with sessions_spawn(runtime="acp", acp_agent="claude",
# task=..., cwd=..., mode="oneshot") then sessions_yield; the sub-agent skill
# has the routing table. The CLI is for checks and manual runs:
agentos acp doctor claude --probe            # CLI on PATH, adapter, ACP initialize
agentos acp run codex "List the failing tests" --cwd ~/code/app --json
# `acp run` is for the user's own terminal: inside an agent session (your shell,
# a cron job or script, a harness) it exits 1 with ACP_AGENT_SESSION. Use
# sessions_spawn(runtime="acp") instead.
agentos acp sessions                         # then: agentos acp cancel|close <full key>
# An agent stops its own harness with subagents(action="kill", session_key=...),
# never with this CLI.
agentos config set acp.permission_mode approve-reads   # reads auto-allowed, rest asks
agentos config set acp.permission_mode auto            # asks only before a command that cannot be taken back
agentos agents add research --name Research --model gpt-5.4-mini --description "research agent"
# Omit both flags to inherit gateway routing. --model alone uses the gateway provider.
# An explicit provider requires a model and bypasses gateway routing and fallbacks.
agentos agents add analyst --provider ollama --model qwen3:8b
agentos agents add writer --skills summarize,docx   # only these skills ("" = none; default all)
agentos agents delete research -f   # also drops it from other agents' allow_agents
# A team (coordinator + researcher + writer + reviewer, role contracts, one config
# write; exits 2 and changes nothing if an id exists; --prefix at most 40 characters,
# each id at most 64). Restart after. User's call:
# from an agent's session `agents add|delete|bind|unbind` and `team create` exit 2.
agentos agents team create --non-interactive [--prefix editorial] [--workspace-root DIR] [--json]
# Workspaces: `main` is workspace_dir; any other agent without --workspace gets
# <workspace_dir>-<id> beside it (~/.agentos/workspace-<id>), team members too unless
# --workspace-root DIR (then DIR/<id>). Earlier installs kept them in
# <workspace_dir>/agents/<id>; the gateway moves those at start and leaves a link.
# Your own roles: [[roles]] id/name/description/persona/instructions/skills/model/avatar,
# 2-12 roles, coordinator = first role (or top-level coordinator / --coordinator).
agentos agents team create --roles roles.toml --prefix acme --non-interactive
# A new team's coordinator gets subagents.max_concurrent_children = its number of
# specialists (preset: 3), at most the gateway's child-run cap (task_runtime
# max_nested_concurrency + max_concurrency - subagents.subagent_reserved_slots, 6 by
# default); the output says when the cap bounds it. Existing agents are not changed.
# A team you started yourself (console or your own DM) may start ACP harnesses. With
# worktree=true the harness gets a managed git worktree (a team member may take one of
# the project the chain was started in: cwd omitted or that path) and, with [acp]
# owner_worktree_mode unset, follows your permission mode: auto under Auto (only a
# command that cannot be taken back is asked), approve-all under Bypass (nobody is
# asked), prompts to you under Ask. Its completion names the worktree, branch, changes
# and `git -C <repo> merge <branch>`. A cwd under [acp] allowed_cwds follows your mode
# the same way; in the live workspace each prompt comes to you under the default ask,
# naming the agent.
# Subagents are unattended otherwise (cron, channel, API: refused). One agent's harnesses
# without prompts everywhere (user's call; then worktree=true or an [acp] allowed_cwds dir):
# agentos config set acp.agent_permission_modes '{ researcher = "approve-all" }'
# ("auto" in place of "approve-all": still asked before a command that cannot be taken back)
agentos agents add research --role researcher    # seed one bundled role; never overwrites files
agentos agents list --tree                        # team members under their coordinator
# subagents.delegation_mode = "prefer"|"suggest"|"off" (per [[agents]] or agents_defaults) is
# prompt guidance naming the allow_agents targets; it never changes tool policy.
# Route one Telegram group of the "personal" bot to the ops agent (restart after).
agentos agents bind --agent ops --channel telegram --account personal --peer-kind group --peer -1001234567890
agentos agents bindings --json
# The web console decides setup proposals only after an unlock, once per browser: `agentos console
# --unlock` asks the running gateway for a single-use nonce (2 minutes) and prints a link with only
# #unlock=<nonce> (local gateway, your own terminal only; an agent session is refused). Never print
# it, paste it or send it anywhere. The unlocked browser is remembered (30 days after its last use,
# `[setup] console_remember_days`; listed in Settings > Approvals). Without an unlock the console
# reads proposals but cannot decide them or edit agents, routes and session access.
# `[setup] auto_apply = "operator"` (default) applies the owner's own setup requests at once,
# except changes to an agent's own access or session_access, which stay a pending card (one click);
# "all" applies those too (never from a chat DM); "never" keeps approval for every change. The
# gateway announces every automatic apply itself. Both settings are owner-only; a remembered
# browser is unlocked again at most 90 days after the unlock (console_remember_days is 1-90).
agentos console            # the console link, no secret
agentos console --unlock   # the unlock link (owner only; printed, never opened: --open is refused with it)
agentos console --lock-all # forget every remembered console browser (owner only; works with the gateway stopped)
# Node declarations, approvals and commands, operator terminal only (refused from an agent session).
# Use agentos config reload to apply tools.node.enabled without a restart.
# In coding, messaging or minimal profiles add node to tools.allow as well.
# Only `invoke` runs anything on a node. The agent's own way in is the `node` tool: off until
# `[tools.node] enabled = true`, only in a turn the owner typed at the desktop app, console or CLI,
# `list` plus `invoke` of notify / clipboard.write (Auto, Bypass),
# never clipboard.read, screen.capture, system.run or camera.*; the node's answer is untrusted data.
agentos nodes list
agentos nodes describe NODE_ID
agentos nodes approvals
agentos nodes approve NODE_ID [--dangerous NAME]  # gateway host only. Replaces the decision. Repeat for each dangerous command, including clipboard.read.
agentos nodes reject NODE_ID
agentos nodes remove DEVICE_ID  # forget the decision, including for an offline node
agentos nodes invoke NODE_ID COMMAND [--params JSON] [--timeout S] [--yes]  # runs one command the node declares now, the approval holds and the gateway's policy allows (notify, clipboard.read, clipboard.write, screen.capture, system.run, camera.NAME);
                                         # prints the node's answer, exit 1 when the node reported a failure; --timeout 30 by default, at most 120; clipboard.read, screen.capture, system.run and camera.* ask first (--yes skips) and run on the gateway host only
# Paired devices ([auth.devices] mode = "required": a remote connection must prove a device key
# on top of the gateway token). The owner's own terminal only; never run these for the user from
# an agent session (they are refused there).
agentos devices request --gateway-url wss://HOST/ws [--label NAME]  # unpaired machine, paired devices required
agentos devices pending                  # host owner compares request and device IDs with requester
agentos devices approve REQUEST_ID       # host owner, vault password, within 5 min. Use the returned code with enroll on the same key within 120 s.
agentos devices reject REQUEST_ID        # host owner discards a request
agentos devices pair [--label NAME]      # on the gateway's machine: asks the vault password (opens a vault not open yet with it; one you locked stays locked), prints a code (120 s, one device); NAME is the device's name in the list;
                                         # from a machine already paired: no password, the request is signed with its device key
agentos devices enroll --code CODE --gateway-url wss://HOST/ws [--new-key]   # on the machine being paired; refuses a gateway on this machine; an already-paired or revoked key is refused without spending the code; --new-key pairs a new key in place of a revoked one; the old key file is replaced only after the gateway pairs the new key (other gateways must then pair this machine again)
# Once paired the CLI signs only at the host it was paired at. Any other command from an unpaired or
# revoked machine fails with DEVICE_NOT_PAIRED (pair + enroll again).
# a browser (phone) pairs a passkey on the console's own screen with the same code; needs an https [gateway] public_origin
agentos devices list                     # paired devices
agentos devices revoke-sessions [DEVICE_ID]  # host must name a device, paired machine can end only its own HTTP sessions. Keeps pairing.
# With devices required, a code suffices for enrollment. The CLI keeps a scoped token alongside the key.
agentos devices rotate-token DEVICE_ID   # host owner, unlocked vault. Prints a secret for that device only. Transfer privately.
agentos devices revoke-token DEVICE_ID   # host owner, unlocked vault. Suspends access until rotation.
agentos devices revoke DEVICE_ID         # host owner or the signed device itself. closes its connections and sessions; works vault-locked; devices.revoke_not_persisted = cut off now, back after a restart until the file is writable
agentos devices reset                    # gateway stopped + vault password: forget every device
# Which sessions agents' session tools reach (the owner's CLI/web exempt), and
# which agents may spawn/message each other. Defaults are fully open:
agentos config set session_access.visibility tree   # all|agent|tree|self
agentos config set session_access.agent_to_agent false
# Sessions that message each other (sessions_send returns the other session's
# answer, or 'pending' and the answer arrives later as a message) are bounded:
agentos config set session_access.max_exchange_hops 4       # depth of one exchange (default 8)
agentos config set session_access.max_exchange_messages 16  # sends in one exchange (default 32)
# Steering or stopping another session's running turn (sessions_send mode=steer|preempt,
# sessions_cancel, subagents steer): by default only on sessions the caller spawned,
# never on a turn the owner started.
agentos config set session_access.control none     # tree (default) | pairs | none
agentos config set session_access.control_pairs '[["coordinator","researcher"]]'   # with control = pairs
# Wallet vault + Uniswap trading (Base, Robinhood Chain). The vault password is
# prompted or read from AGENTOS_WALLET_PASSWORD — never put it on the command
# line. Swaps you run inside an agent turn are agent-initiated: above
# trading.approval_threshold_usd they wait for the user in the app, and
# trading.daily_cap_usd per wallet per day is enforced by the engine.
agentos wallet setup [--mode auto|manual]   # once; default [trading] unlock_mode; auto = unlock.key, manual = per session
agentos wallet create --label main / list / balances [--chain base|robinhood] [--refresh]
agentos trade status --json             # swap route, vault unlocked? limits; ledgerRepair set → agentos trade sync --full once; chains[].rpcUsage = RPC calls sent since start; chains[].authPausedUntil/authPauseReason = refused-key pause (ms/refusal), null when none runs
agentos trade probe                     # is the swap route (the AgentOS DEX, no key) reachable? (exit 1 when not ok)
agentos trade tokens --chain robinhood AAPL --json     # verified Stock Tokens are flagged
agentos trade quote --chain base --in ETH --out USDC --amount 0.01 --json
agentos trade swap --chain base --in ETH --out USDC --amount 0.01 --wait --json
agentos trade orders --status awaiting_approval [--kind swap|send|revoke|bridge|lp_collect|lp_remove|lp_add] / approve <id> [--yes] / reject <id>   # approve (owner-only) shows the order — every leg of a multisend — and asks; --yes is required with --json or when stdin is not a terminal
agentos trade send --chain base --token USDC --to <addr> --amount 25 --json   # several --to = one batch; agent sends always wait for approval
agentos trade allowances --json / revoke --chain base --token <addr> --spender <addr>   # live ERC-20 allowances (logs re-read at most once a minute; --full at once); approve(spender, 0)
agentos trade decode --chain base <txhash> --json / network --json   # explain a tx; head block, gas, RPC health
agentos trade lp pool <token|TOKEN/QUOTE|poolId> [--chain base|robinhood] [--quote Q] [--fee 0.05] --json   # Uniswap V4 read: deepest pool (or the one on --fee: 0.05 / 0.05% / 500 / dynamic), reserves, TVL, launcher, LP lock; with --json also writes a chat card; no pool on the tier → trading.lp.not_found listing the tiers that exist
agentos trade lp ranges <token|TOKEN/QUOTE|poolId> [--chain C] [--quote Q] [--fee F] --json / position <tokenId> --chain C --json   # liquidity distribution; one position NFT
agentos trade lp positions [--wallet ADDR]… [--chain C]… [--all] [--budget-seconds N] --json   # every V4 position of the vault's wallets, out of range first (≤ 50 rows, totals over all); --chain repeatable (none = both); answers within 25 s (--budget-seconds 5-300), partialScan + a warning when cut short; --no-card skips the card; a token as --wallet → trading.lp.not_a_wallet
agentos trade lp collect <tokenId> --chain C [--allow-empty] / remove <tokenId> --chain C [--pct 100] [--slippage 1] [--wait] --json   # LP writes on a vault position: one order each, ALWAYS awaiting_approval (whoever asks); remove 100 burns the NFT; collect with zero fees → trading.lp.nothing_to_collect unless --allow-empty
agentos trade lp add <token|TOKEN/QUOTE|poolId> --chain C [--quote Q] [--fee F] (--usd X | --amount-base A [--amount-quote B]) [--range mcap:2M-10M|pct:20|above[:N]|below[:N]|full|ticks:LO:HI] [--to-position <tokenId>] [--wallet ADDR] [--slippage 1] [--wait] --json   # mint / top up; default range pct:20; above:N = one-sided all-token band from just above the price up N % (below:N = all-quote, down N %; N default 20); no auto-swap (short side → trading.insufficient_balance); an agent's add counts toward the daily cap; confirmed + --json → refreshed position card
agentos trade markets <token> [--chain C] [--side all|quote|base] [--min-tvl 10000] [--limit 50] [--lookalikes] [--deep] --json   # every pool the token trades in on every DEX ("pairs of NVDA", "what trades against X", "tokens priced in X"): quote section = tokens priced in it, base section = it priced in others; default chain robinhood (only trade command that defaults to it); lookalikes hidden unless --lookalikes; --json writes a markets-cards/ chat card; one pool's liquidity stays lp pool
agentos trade dca create <token> --usd X --every 30m|2h|1d|1w|<seconds> (--cap X | --runs N) [--max-price X] [--quote Q] [--chain C] [--wallet ADDR] [--slippage 1] [--name …] [--start now|next] --json   # DCA mandate the engine runs itself under a hard cap; from an agent ALWAYS awaiting_approval (user approves on the card / Missions panel); --json writes a dca-cards/ chat card
agentos trade dca list [--all] [--wallet ADDR] --json / show <id> --json   # mandates: status, spent of cap, next buy, avg vs price now
agentos trade bridge quote --chain base --to-chain robinhood --token ETH (--amount 0.01 | --usd 20 | --pct 50) --json   # AgentOS DEX bridge: what arrives on the other chain, fees, the bridge chosen (Relay or Across), whether it waits
agentos trade bridge create --chain base --to-chain robinhood --token USDC --amount 25 [--note …] [--client-id …] [--wait] --json   # ETH↔ETH / USDC↔USDG between Base and Robinhood Chain; from an agent ALWAYS awaiting_approval; confirmed = funds landed on the destination
agentos trade bridge status <orderId|requestId> --json   # deposit tx, the bridge's fill status, destination tx
agentos trade dca approve|reject|pause|resume|stop|run|update <id> … --json   # the user's only (trading.operator_required for an agent); run = buy now [--wait]; update [--usd] [--cap] [--runs] [--every] [--max-price] [--name]; stop/reject take --reason
agentos trade trigger create <token> (--below 3800|-10% | --above 5000|+15% | --trail 10) (--sell (--pct 50 | --amount 0.05 | --usd 100) | --buy --usd 50 | --alert) [--quote Q] [--chain C] [--wallet ADDR] [--slippage 1] [--name …] [--for 7d] --json   # --quote defaults to the chain's USDC, or the native coin when USDC itself is the token; price trigger (stop-loss, take-profit, trailing stop, buy the dip, alert) the engine watches and fires itself after 2 confirming checks; never poll the price or schedule a cron for it; from an agent ALWAYS awaiting_approval (user approves on the card); --json writes a trigger-cards/ chat card
agentos trade trigger list [--all] [--wallet ADDR] --json / show <id> --json   # triggers: status, condition, price now and distance, checks, recent fires
agentos trade trigger approve|reject|pause|resume|stop|fire <id> … --json   # the user's only (trading.operator_required for an agent); fire = fire now [--wait]; stop/reject take --reason
agentos trade protect <token> --tp 4560|+20% (--sl 3420|-10% | --trail 10) [--pct 100 | --amount 0.05 | --usd 100] [--tp-pct 50] [--alert] [--quote Q] [--chain C] [--wallet ADDR] [--slippage 1] [--name …] [--for 7d] --json   # bracket: take-profit + stop-loss on ONE position, whichever fires first stops the other (OCO); default the whole position (--pct 100); --tp-pct 50 takes profit on half, the stop guards the rest; --alert = range alert, no size; a request with an exit above AND below is one bracket, never two triggers; from an agent ALWAYS awaiting_approval (one Approve & arm for both legs); --json writes a trigger-cards/bracket-… chat card
agentos trade bracket list [--all] [--wallet ADDR] --json / show <id> --json   # brackets (brk_…): status, both lines with the price now between them, upside/downside, reward:risk, each leg's checks, fires
agentos trade bracket approve|reject|pause|resume|stop|fire <id> … --json   # the user's only (trading.operator_required for an agent); act on both legs; fire [--leg tp|sl] [--wait] = fire one leg now (default the nearer); stop/reject take --reason; the legs refuse trade trigger writes and are not in trade trigger list
agentos trade portfolio / history / limits <addr>
agentos cron list / add / run <id> / runs
agentos cron remove <id> -y --json
agentos channels edit <name> --field key=value
agentos channels logout <name> -y
agentos channels pairing clear-pending <name>
# --job-kind decides what fires. Default 'auto' = reminder: --text is delivered
# verbatim and NO LLM runs, so a job that should think needs agent_turn.
agentos cron add --every 1h --job-kind agent_turn --text "Summarize updates"
# script jobs run a file in ~/.agentos/scripts/ and deliver its stdout — no
# model, no tokens. Empty stdout = silent; non-zero exit delivers the error and
# fails the job. Relative paths only; CLI/Web callers only (never a channel).
# Subdirectories are fine, and '{job_id}' in the path becomes the new job's id,
# so a job can own a directory named after itself in a single add.
agentos cron add --every 5m --script watch-memory.sh --name memory-watchdog
# ...but a job added from the CLI has no chat to deliver into, so that stdout
# only reaches the run record. --session-key names the chat it reports into
# (the run stays isolated). Web UI / in-chat jobs already carry their session.
agentos cron add --every 5m --script watch-memory.sh --session-key "$KEY"
# 'runs' shows each run's Output + Delivery; Output is a 500-char preview.
# 'output' prints one run in full — latest by default, or --run <run-id>.
# Delivery 'fwd:no_session_target' == printed something, reached no chat.
# In chat, the cron tool reads the same history via action="runs" — use it to
# answer "what did that job do?" instead of guessing from the schedule. Editing
# a job in chat is action="update" (action="get" reads its settings, clone_from
# on add derives a second one) — never add-a-replacement + remove, which resets
# kind, tz, tool policy, and delivery to defaults.
# cron run returns once the run has started (status accepted, started: true);
# it keeps going on the gateway, so check cron runs / cron output for the result.
agentos cron run <id> -y [--json]
agentos cron runs <id> [--json]
agentos cron output <id> [--run <run-id>] [--json]
# --script on an agent_turn is a pre-run collector instead: its stdout becomes
# the turn's context, and a tick that prints nothing skips the turn (no tokens).
agentos cron add --every 10m --job-kind agent_turn --script watch_rss.py \
  --script-arg --url --script-arg https://example.com/feed.xml \
  --text "Summarize anything urgent."
# An agent-turn job runs at a permission mode: --mode ask|auto|bypass (the older
# --elevated = --mode auto, --elevated-mode full = --mode bypass). A new job the
# owner creates without --mode runs at the owner's current mode, never above auto.
# With a mode it CAN run shell-based skills unattended on the host as the user, no
# sandbox; what the mode asks about (auto: commands that cannot be undone, secret
# files) goes to the approval queue and the run waits. A job with no mode (older
# jobs, --no-elevated, cron_default_mode does not change that) has no shell and no
# file writes. See docs/cli.md before suggesting either. Jobs the in-agent
# cron tool creates from a chat are stored elevated=off and never get a mode,
# except from the owner's own DM while it runs at auto (capped at auto).
# The owner's own DM may also give the cron tool tool_policy.delegation and
# agent_id (e.g. agent_id="cmo" for "every morning the CMO plans content"); scripts
# stay console-only. See docs/scheduling.md#schedule-a-team-job-from-your-own-direct-message.
agentos cron add --every 6h --agent main --mode auto --name "LP check" --text "..."
# A cron turn cannot start subagents unless the job has --delegation (agent_turn
# only, off by default, owner-only: not settable from a chat other than the
# owner's own DM, and refused from an agent's shell with cron.operator_required). The turn then gets
# sessions_spawn + sessions_yield; in a cron turn sessions_yield WAITS for the
# subagents and returns their results in the same turn, and so does every
# subagent under the run for its own subagents (nothing under the run is ever
# woken later; runtime="acp" is refused there). A subagent never gets more tools
# or elevation than the job; another agent must be in the job agent's
# subagents.allow_agents; a subagent that fails or is cancelled fails the run;
# subagents still running at --timeout are stopped, so size --timeout for the
# whole delegated job.
agentos cron add --cron "0 7 * * *" --agent coordinator --job-kind agent_turn \
  --delegation --timeout 2700 --name daily-brief --text "Write the brief, have the reviewer check it."
agentos cron update <id> --no-delegation
# A scheduled run cannot start a coding harness (runtime="acp" is refused there)
# unless the owner granted the job harnesses: --acp <ids> [--acp-mode
# approve-all|approve-reads|deny-all] (agent_turn only; default approve-all =
# edits and commands run unasked in the forced worktree / allowed_cwds dir;
# approve-reads = reads allowed, edits/commands rejected; 'ask' is refused,
# nobody answers a scheduled run). Owner-only like --delegation: refused from an agent's shell
# with cron.operator_required; in chat only the owner's console or own DM may
# pass tool_policy.acp to the cron tool. The job's turn then calls
# sessions_spawn(runtime="acp", acp_agent=<a granted id>, worktree=true or a cwd
# under [acp] allowed_cwds) and sessions_yield, which returns the harness's
# answer in the same turn. Other ids fail with ACP_AGENT_NOT_GRANTED; the
# harness is oneshot and is stopped at the job's --timeout; with --delegation
# the job's subagents may use the grant too.
agentos cron add --cron "0 3 * * *" --job-kind agent_turn --name nightly-fix \
  --acp codex --acp-mode approve-all --timeout 3600 --text "Have Codex fix the failing test in ~/Code/my-app."
agentos cron update <id> --no-acp
# A job that codes needs three grants; --dev gives them in one flag: --elevated
# (a shell and file writes), --delegation and --acp for every harness installed
# on the gateway (or the ones --acp names), approve-all. `cron add`, `update`
# and `status` print what a job cannot do with the grants it has (the JSON row's
# missingGrants; the cron tool's missing_grants): a job without them still runs
# and reports success. In chat: tool_policy={"dev": true} (console only; a DM
# running at ask may not give the shell).
agentos cron add --cron "0 3 * * *" --job-kind agent_turn --name nightly-dev --dev \
  --timeout 3600 --text "Run the tests in the project; have a harness fix what fails."
# A run still going when the next one is due: --concurrency forbid (default,
# skip it), replace (cancel the running one), allow (run both). After a laptop
# sleep an overdue job runs once, not once per missed slot.
agentos cron update <id> --concurrency replace
agentos memory status --deep --agent main
agentos memory index --force --agent main
agentos memory recall status --session <session-key> --show-block   # what recall injected
agentos memory recall pause --session <session-key>                 # resume to undo
agentos memory forget --session <full id or key> --dry-run --json  # what a session taught the agent
agentos context --top 10 --json
agentos doctor --quick --json          # --deep is the default; --token T for a token-mode gateway
agentos models list --provider openrouter -c tools --json
agentos search status                  # optional provider id: agentos search status brave
agentos auth logout xai
agentos dist -o workspace-state.json
agentos reset --key <session-key>
agentos replay -s <session-key> -t <turn-id>   # print a recorded turn; read-only
agentos cost                   # usage + billed spend, estimated for calls without a positive charge
# cost support filtering and grouping:
# agentos cost [--by-model] [--json] [--csv]
# agentos cost --start-date YYYY-MM-DD --end-date YYYY-MM-DD
# agentos cost --daily | --by-agent [--start-date …] [--end-date …] [--tz <IANA|+07:00>] [--json] [--csv] [--export <path>]
#   sums per local day / per agent; default last 7 days, max 400; no other filter. A day before the first record is
#   "not recorded" (null in JSON), never $0. User-only: refused (usage.operator_required) from an agent's shell
# agentos cost --agent-id <agent-id> --channel-type <channel-type>
# agentos cost --tool-name <tool-name> --skill <skill-name>
# agentos cost --limit <n>   # max rows, most recent first (default 500, max 5000); truncated=true when more match, total still covers all
#   missedCalls=true (JSON) / "Incomplete: …" line: some calls in the range could not be recorded, figures may be too low
# agentos cost --export /path/to/export.csv
agentos cost savings           # what the Pilot Router saved, from the local decision log
# agentos cost savings [--json] [--csv] [--start-date …] [--end-date …] [--log-dir …]
# agentos cost savings --pdf /path/to/report.pdf   # branded, shareable PDF
# saved = list-price input-token difference vs. the priciest tier (estimate);
# actual = whole turn. Routing only. Reads ~/.agentos/logs/decisions-*.jsonl,
# no gateway needed.
agentos diagnostics on         # runtime diagnostics logging
agentos sandbox status         # inspect current sandbox posture
agentos sandbox on             # restore sandboxed posture (clears permissions.mode)
agentos sandbox bypass         # host execution, permissions.mode = "auto"
agentos sandbox full           # host execution, permissions.mode = "bypass" (still asks before moving money)
agentos config set permissions.mode auto   # the permission mode on its own: ask, auto or bypass (owner only)
agentos sandbox reset          # reset posture to defaults
agentos migrate hermes --source <dir> [--profile <name>] [--preset full] [--apply]   # dry-run first, then --apply
```

## Gateway HTTP API

The gateway is also a REST + WebSocket server on port 18791:
`GET /api/config|sessions|agents|cron|usage|system/status|channels/status`,
`POST /api/chat`, `GET /api/chat/history`, approvals endpoints under
`/api/approvals*`, `POST /api/v1/rpc` (`{id?, method, params?}` → `{id, ok,
payload|error}` for an allowlist of reads and of methods that create, rename or
send (a `chat.send` there runs a turn exactly as over WS); config writes,
secrets, env, trading, restarts and deletes answer 403 `FORBIDDEN`),
`POST /api/v1/tools/invoke` (run one tool, no model turn; `dry_run` returns
the resolved policy), `POST /api/v1/hooks/*` (inbound webhooks, `[hooks]
token`), and `WS /ws` (primary RPC transport for `sessions.*`; `artifacts.download` mints ticketed file URLs,
`workspace.files.list|read|download|resolve` are the read-only workspace
browser of the desktop app and the web chat's Files tab, and `browser.status|
snapshot|start|navigate|history|tabs.select` the web chat's view of a
session's browser (both user only: refused to an agent's connection; no file
write method, no script input),
`push.web.*` manages approval push subscriptions, `config.changed` reports
edits of the config file the gateway applied or skipped). On loopback binds
auth is optional; on public binds the `[auth]` token gates every request
(or, in `trusted-proxy` mode, only the listed reverse proxy is admitted).
Full reference: `docs/http-api.md` (https://useagentos.dev/docs/http-api).

## Key paths

| Path | What |
| --- | --- |
| `~/.agentos/` | state root (override: `AGENTOS_STATE_DIR`) |
| `~/.agentos/config.toml` | user-global config |
| `./agentos.toml` | project-local config (wins over global) |
| `~/.agentos/skills/` | managed skills (installed via `skills install`) |
| `~/.agentos/skills-taps.json` | registered skill taps |
| `~/.agents/skills/` | personal skills layer |

## Troubleshooting

- **Anything broken** → `agentos doctor` first; it prints recovery steps.
- **Setting doesn't take effect** → confirm which file won:
  `agentos config get <key>`; remember `./agentos.toml` beats
  `~/.agentos/config.toml`; restart the gateway after edits. A hand edit of
  an owner-only setting (trading, hooks, tools, permissions, sandbox, auth,
  safety, workspace, ACP, MCP, gateway_control, ...) is held — across restarts
  too — until the user runs `agentos config reload`. From an agent's
  connection those settings are refused outright, and so are the model,
  embedding, judge, image, audio and search endpoints (`llm.base_url`,
  `llm.proxy`, `memory.embedding.base_url`, …, `search_proxy`), a provider
  profile's or channel's endpoint, `budgets`, `agents` and `bindings`;
  `agents.create`/`update`/`delete` and `agents.bindings.add`/`remove` fail
  with `agent.operator_required`.
- **Gateway won't bind publicly** → intentional auth guard; see the
  public-bind recipe above.
- **Provider/model errors** → `agentos providers status`,
  `agentos models list`, then `agentos providers configure …`. The `circuit`
  column shows the failover circuit breaker: `open (42s)` means recent
  provider-health failures parked it and turns are on the fallback chain; it
  re-probes itself, so tune `[llm.circuit_breaker]` rather than restarting.
- **Skill missing from prompt** → do not guess from the layer. Ask the
  surface that knows: the `availability.reason` on a `skills.list` row, or the
  `[not offered] …` line the agent's own `skill_list` prints. Then act on the
  reason:
  - `ineligible` → the detail names the missing binary or variable;
    `agentos env set <NAME> --stdin` applies to the running gateway, no
    restart, and the skill becomes eligible on the next turn.
  - `prompt_budget` → the skills block is full. Raise
    `agentos config set skills.max_skills_prompt_chars 32000` (default 28000)
    and restart the gateway. The gateway also logs
    `skills_filter.budget_truncated` with the dropped names. Truncation goes
    lowest-precedence layer first (`extra`, then `bundled`), so this shows up
    as shipped skills disappearing while `managed`/`personal`/`project`/
    `workspace` ones survive.
  - `not_retrieved` → only possible with `skills.filter_enabled = true`
    (off by default); raise `filter_top_k` or reword the request.
  - `tool_gate` / `fallback_superseded` → about the session's tool surface,
    not the skill; check `[tools]`.
  - `model_invocation_disabled` → working as declared; the skill is for a
    person to run, not the agent.
- **Skill shows "ready" in the Web UI but the agent will not use it** →
  that is `availability`, not `eligible`. A skill can be perfectly installed
  and still be withheld for any of the reasons above; the Skills screen labels
  it on the card.
- **Deep debugging** → `agentos diagnostics on`, reproduce, then
  `agentos replay` on the recorded turn.

## Docs map

`docs/README.md` is the index; per-topic pages mirror to
`https://useagentos.dev/docs/<page>`: `quickstart`, `cli`, `configuration`,
`gateway`, `http-api`, `providers-and-models`, `channels`, `operations`,
`scheduling`, `sessions`, `usage-and-cost`, `tools-and-sandbox`,
`approvals-and-permissions`, `mcp-server`, `troubleshooting`, and
`features/skills`, `features/agentos-router`, `features/memory`,
`features/browser`, `features/compaction-and-cache`.
