# CLI Reference

The `agentos` CLI is the fastest way to configure, run, inspect, and
automate AgentOS.

Run:

```sh
agentos --help
agentos <command> --help
agentos --version
```

`--version` prints the installed version and exits, so the version is
available without `uv tool list` or `pip show`.

## Main Commands

| Command | Purpose |
| --- | --- |
| `agentos init` | Initialize a workspace. |
| `agentos upgrade` | Upgrade AgentOS and restart the managed gateway to match. |
| `agentos doctor` | Diagnose readiness and print recovery steps. |
| `agentos onboard` | Run or inspect first-run setup. |
| `agentos auth` | Provider logins that are not API keys (`login`/`status`/`logout`; xAI today). |
| `agentos configure` | Reconfigure provider, router, channels, search, x-search, image generation, or memory embedding. |
| `agentos config` | Get or set configuration keys (`get`/`set`); `reload [--config PATH]` applies the config file, including the owner-only settings (trading, hooks, tools, permissions, sandbox, auth, safety, workspace, ACP launch and permission settings, MCP servers, `gateway_control`, ...) that neither a file edit nor a restart applies by itself: with a gateway running it applies the file there, with none it records the file's values as approved for the next start. `reload` is refused from an agent's session. |
| `agentos env` | Read or write `~/.agentos/.env` credentials (`list`/`get`/`set`/`import`/`unset`). |
| `agentos gateway` | Run and manage the gateway server. |
| `agentos console` | Print the web console's link; `--unlock` asks the running gateway for a single-use nonce (about two minutes) and carries only that in the link's fragment so the console can approve setup proposals; the browser it unlocks is remembered (30 days after its last use, never past 90 days after the unlock) so it needs no second unlock; `--unlock` never opens a browser (`--unlock --open` is refused: a browser's command line would expose the nonce): copy the printed link into your own browser. `--open` alone opens the plain link; `--lock-all` forgets every remembered browser (with the gateway stopped it deletes the stored proofs from the database instead). Local gateway and your own terminal only. |
| `agentos nodes` | Inspect, decide on and run [node commands](remote-access.md#inspecting-connected-nodes). Use `list`, `describe NODE_ID`, `approve NODE_ID [--dangerous NAME] [--yes]`, `reject NODE_ID`, `approvals` or `remove DEVICE_ID`. `invoke NODE_ID COMMAND [--params JSON] [--timeout S] [--yes]` [runs one command](remote-access.md#running-a-command-on-a-node) the node declares, you approved and the gateway's policy allows. It prints the node's answer, exits 1 when the node reported a failure and asks before a dangerous command, including `clipboard.read`. For `system.run`, the prompt shows the parameters. The [agent node tool](remote-access.md#the-agents-node-tool) is separately enabled in `[tools.node]` with `enabled = true`, followed by `agentos config reload`. Put `--json`, `--gateway-url` and `--config` before the subcommand. |
| `agentos devices request`, `pending`, `approve`, `reject` | [Request a key-bound pairing code](remote-access.md#requesting-a-key-bound-pairing-code) with `request --gateway-url URL [--label NAME]` on the unpaired machine. On the gateway host run `pending`, compare both IDs, then `approve REQUEST_ID` (vault password) or `reject REQUEST_ID` within five minutes. Finish with `enroll` using the same key. All accept `--json`. |
| `agentos devices` | Paired devices, for a gateway with `[auth.devices] mode = "required"` (see [remote access](remote-access.md#paired-devices)). On the gateway's own machine, in your own terminal: `pair [--label NAME]` asks the vault password (and opens a vault that is not open yet with it, unless you locked it with `agentos wallet lock`) and prints a single-use code (8 characters, 120 seconds; a new code voids the last, and five failed redemptions void the live one); `list`; `revoke DEVICE_ID` ends a device, closing its connections and sessions (works with the vault locked; `devices.revoke_not_persisted` means it is cut off now but the file could not be written, so it returns at the next restart until that is fixed); `reset` forgets every device (gateway stopped; asks the vault password). `rotate-token DEVICE_ID` and `revoke-token DEVICE_ID` change or suspend one credential. A paired machine can revoke only itself. It may also use `pair` and `list`. `pair` then asks no password and is sent as a request signed with this machine's device key. On the machine being paired: `enroll --code CODE --gateway-url wss://… [--new-key]` makes this machine's P-256 key (`~/.agentos/wallets/cli-device.json`, 0600, never sent) and pairs its public half; it refuses a gateway on this same machine, and a key that is already paired, revoked or one too many is refused with its own error (`devices.already_paired`, `devices.key_revoked`, `devices.full`) without spending the code; `--new-key` pairs a new key, which is how a machine whose key was revoked pairs again; the key file is replaced only once the gateway has paired the new key, so a wrong or expired code leaves the old key and its pairings alone (after that, pairings with other gateways made with the old key are lost). The label given to `pair` is the device's name; `enroll` names it only when `pair` gave none. Once paired, every `agentos` command signs that gateway's connect challenge with the key, but only at the host it was paired at (the key file is not encrypted: anything running as you can read it), and signs the requests the gateway takes from a device only signed (approvals, key export, minting a pairing code; `device.signature_required` otherwise) by itself, without asking: a paired machine's key file is the whole proof. From a machine that is not paired, or was revoked, every command outside the pairing surface fails with `DEVICE_NOT_PAIRED` and says how to pair. A browser pairs with a passkey instead, on the console's own screen, with the same code (needs an https `[gateway] public_origin`). `--json` on all but `reset`. |
| `agentos chat` | Start interactive terminal chat. |
| `agentos agent` | Run a single automation-friendly agent turn. |
| `agentos sessions` | List, inspect, rename, pin, resume, abort, delete, or export sessions. |
| `agentos acp` | Drive external coding harnesses (Claude Code, Codex, Gemini CLI, ...) over ACP: `list`, `doctor`, `run`, `sessions`, `cancel`, `close`. |
| `agentos wallet` | Create, import, export and unlock wallets in the engine's vault; show balances. |
| `agentos trade` | Quote and swap tokens on Base / Robinhood Chain through the AgentOS DEX; orders, approvals, history, PnL; Uniswap V4 liquidity; DCA mandates; price triggers (stop-loss, take-profit, trailing stop, buy-the-dip, alerts); brackets (take-profit + stop-loss on one position, one cancels the other). |
| `agentos skills` | List, search, view, install, update, publish, inspect, and tap skills. |
| `agentos memory` | Inspect and maintain memory. |
| `agentos channels` | Configure and inspect messaging channels. |
| `agentos providers` | Configure and inspect LLM providers. |
| `agentos search` | Configure and use web search. |
| `agentos sandbox` | Inspect or change default sandbox posture. |
| `agentos cron` | Manage scheduled AgentOS runs. |
| `agentos flows` | List, inspect and run Image Flows (node-graph image workflows built in the desktop app): `list`, `show`, `nodes`, `models`, `run`, `runs`, `stop`. |
| `agentos cost` | Inspect usage and cost. |
| `agentos cost savings` | Report what the Pilot Router saved against the priciest configured tier. |
| `agentos usage quota` | Show the Claude Code and Codex subscription windows (5-hour, weekly). |
| `agentos context` | Show the fixed per-request context cost and what each tool profile would cost. |
| `agentos diagnostics` | Enable or disable runtime diagnostics logging. |
| `agentos replay` | Replay a recorded turn from the decision log. |
| `agentos migrate` | Import state from external agent runtimes. |
| `agentos models` | Inspect available models. |
| `agentos agents` | Manage durable agents and the bindings that route channel messages to them. |
| `agentos mcp` | Manage the MCP servers AgentOS connects to as a client: `list`, `status`, `add`, `remove`, `enable`, `disable`, `probe`, `doctor`. |
| `agentos mcp-server` | Run the AgentOS MCP server bridge. |
| `agentos dist` | Emit a reproducible workspace-state inventory. |
| `agentos reset` | Reset a session, rotating it to a fresh transcript. |

### Confirmation prompts

Every command that asks before it acts follows one rule. On a terminal it asks;
the skip flag (`--yes` / `-y`, `--force` / `-f` for `agents delete`,
`--non-interactive` for `agents team create`) skips the question. When stdin is
not a terminal (a script, `echo y | ...`) the question is not asked and a piped
answer is not read: the command exits 2 at once and names the flag. With
`--json` and no skip flag it exits 2 with `{"error": {"code":
"CONFIRMATION_REQUIRED", ...}}`, except `agents team create`: with `--json` it
does not ask and creates the team, as with `--non-interactive`. On Windows, Git Bash and other mintty
terminals count as a terminal. The commands: `sessions delete`, `agents
delete`, `agents team create`, `checkpoints restore`, `env
get --reveal`, `env unset`, `wallet remove`, `cron run|remove`, `channels
start|restart|logout`, `trade approve`, `trade dca|trigger|bracket approve`.

### A config file that does not load

When `config.toml` is not valid TOML, or a setting in it or in an
`AGENTOS_GATEWAY_*` variable has a value that is not allowed, a command that
needs the config prints the reason and exits 2. It names the line, or each
setting, and not the value. With `--json` the error is
`{"error": {"code": "CONFIG_ERROR", ...}}`; the `gateway` commands and `config
reload` print text. `gateway run` exits 78, `config reload` and `acp run` exit 1.

## Run Surfaces

Web UI and gateway:

```sh
agentos gateway run
agentos gateway start --json
agentos gateway status
agentos gateway status --deep --json
agentos gateway restart
agentos gateway stop
agentos gateway install --port 18791
agentos gateway uninstall
agentos gateway api-key laptop
```

`gateway run` and `gateway start` take `--port`, `--bind` / `--listen HOST`
(an explicit host, bind mode `custom`) and `--bind-mode loopback|lan|tailnet|custom`,
which overrides `[gateway] bind`. `tailnet` listens on the `tailscale ip -4`
address and on `127.0.0.1`, and fails to start rather than fall back to
`0.0.0.0` when Tailscale is unavailable; `lan` and `tailnet` need token auth.
`status`, `stop` and `restart` follow the bind mode `start` recorded (or take
`--bind-mode`). Without `--port` they look at the port the running gateway
listens on, and at the config's port only when none runs. The same goes for the
host of a gateway started with `--listen`. An explicit `--port` or host wins. To
move a gateway to another port or host, stop it and start it there: `restart`
keeps both, also when the config has changed since. When a gateway runs but does
not answer where `restart` looks, `restart` exits 3 with `GATEWAY_RUNNING_ELSEWHERE` instead of starting a second
one. A Control UI on a specific public address needs `[gateway]
public_origin = "https://<the address you open>"` (or
`control_ui.allowed_origins`); without it the gateway refuses to start and says
so.
See [Gateway → Host and Port](gateway.md#host-and-port).

`gateway start` waits up to `--timeout` seconds (default 60) for the gateway to
become ready. When the gateway ends before that, for example because the port is
taken, the command stops waiting and exits 1 with `GATEWAY_EXITED`, the reason
and the path of the log. With `--json`, `details` has `exitCode` and `reason`.
`restart` starts the gateway the same way.

For the [OpenAI-compatible API](http-api.md), set `model_override_allowlist`
in `[gateway.http]` to restrict `X-AgentOS-Model` to exact provider model IDs.
Omit it to allow all listed models or use `[]` to disable header overrides.

`agentos gateway api-key <name> [--agent <id>] [--rate-limit <n>]
[--own-sessions] [--json]` makes an API key for those
endpoints: it prints the key once and the `[[gateway.http.api_keys]]` entry
(name and hash) to add to the gateway's config, and writes nothing itself.
`--agent` (repeatable) limits the key to those agents; without it the key reaches
every agent. `--rate-limit` caps the completion requests per minute made with it.
`--own-sessions` keeps the key to the sessions it created itself.
Apply the entry with `agentos config reload`.

`agentos gateway status` (and `--json`) reports **both** the installed CLI
version (`cliVersion`) and the running gateway's version (`gatewayVersion`);
when they differ it sets `versionMismatch` and prints a diagnostic advising a
restart — the normal state right after a package upgrade with `--no-restart`,
or after a manual upgrade. `--json` also carries `drain_budget_ms` (32000:
30 s to drain turns plus 2 s to cancel), `active_turns` (turns running now;
`null` when the gateway is not reachable) and `runtime` — the gateway's
readiness `state` (`starting`, `ready`, `draining`, `safe_mode`), `failing`
and `safe_mode`. The top-level `state` stays the process state (`running`,
`unmanaged`, `not_started`, `stale`, ...). `--deep` adds `service`: whether
`agentos gateway install` put a unit in place and whether it is loaded.

`agentos gateway run` exits `78` (`EX_CONFIG`) when only a configuration
change can fix the start — a config file that does not parse or validate, a
schema migration that cannot apply, a public bind without auth — and `1` for
other failures. See [Supervisor contract](gateway.md#supervisor-contract).

`agentos gateway install [--port N] [--config PATH] [--no-start] [--json]`
runs the gateway as a user service that restarts it when it dies: a
LaunchAgent (`dev.useagentos.gateway`) on macOS, a systemd user unit
(`agentos-gateway.service`) on Linux; not supported on Windows (exit 1). Both
units allow a stop 54 s (`ExitTimeOut` / `TimeoutStopSec`): the gateway's
worst-case drain and teardown plus a 10 s margin. It
refuses when a different unit with the same name exists (run
`agentos gateway uninstall` first) and is a no-op for the same unit.
`--no-start` writes the unit without loading it. `agentos gateway uninstall
[--json]` stops and removes it, and succeeds when nothing is installed.
`agentos gateway stop` cannot stop a service-run gateway (the service would
start it again): it exits 3 and names the `launchctl bootout` /
`systemctl --user stop` command and `gateway uninstall`. Under launchd a
config error (exit 78) waits 5 s, doubling up to 5 minutes, before exiting,
so the LaunchAgent does not respawn a broken config every 10 s. A
gateway that crashes three times in five minutes starts in safe mode
(channels, cron and heartbeat held back); see
[Run as a service](gateway.md#run-as-a-service).

`agentos gateway stop` sends SIGTERM, which runs the gateway's orderly
shutdown (turns in flight get up to 30 seconds, then channels stop and
clients are told). If the gateway is still running after `--timeout`
(default 10 seconds) it sends a second SIGTERM, which cancels the remaining
turns, and only then SIGKILL.

`agentos gateway restart` stops and starts a gateway that `agentos gateway
start` spawned. A healthy gateway the CLI does not manage (started by the
desktop app, launchd, systemd or a terminal `gateway run`) is restarted **in
place** instead: the CLI calls the `gateway.restart` RPC, the gateway drains
its active turns and re-executes itself under the same process id, and the
command returns once the readiness probe passes (`managed: false`,
`details.inPlace: true` in `--json`). `--force` cancels the active turns
instead of draining them. On Windows, where in-place restart is not
available, the command still exits 3 (`UNMANAGED_GATEWAY_RUNNING`). The same
restart is available as `/restart [force]` in the web console and, behind
`[gateway_control] chat_restart = true`, from paired channels; see
[Gateway](gateway.md#when-to-restart). A turn the restart (or a crash) cuts
short is resumed after boot, with read and status tools only when its last
tool calls have no recorded result; `[task_runtime] resume_interrupted_turns
= false` only reports it. `agentos doctor` lists interrupted turns that were
not resumed (`gateway.turn_recovery.not_resumed`); see
[Gateway: interrupted turns](gateway.md#interrupted-turns).

Terminal chat:

```sh
agentos chat
agentos chat --model gpt-5.4-mini
agentos chat --session <session-key>
agentos chat --standalone --workspace /path/to/project
```

### Chat REPL slash commands

`agentos chat` exposes a prompt-toolkit REPL with a slash-command palette.
The most useful ones:

| Command | Purpose |
| --- | --- |
| `/new [title]` | Start a new chat session. The optional title is persisted as the session's display name and shown in the bottom toolbar and `/status`. |
| `/resume <key>` | Resume an existing session by key (or a prefix / display-name match in gateway mode). |
| `/status` | Show the current session, model, permissions, and the active Pilot Router tier (or `auto`). |
| `/model [filter]` | List available models (optionally filtered by name). |
| `/clear` / `/reset` | Clear the current conversation context. The screen is wiped too (including scrollback), so the cleared turns are gone from view as well as from context. |
| `/compact` | Compact older context into a summary. |
| `/cost` | Show per-session token and cost totals. |
| `/save [path]` | Save the transcript to a Markdown file. |
| `/c0` … `/c3` | Pin the Pilot Router to a configured tier for this session. The pin appears in the bottom toolbar (e.g. `tier:c3`) and stays active until you exit or run `/auto`. |
| `/use <model-id>` | Pin the route to a specific model, outside the configured tiers. The model must belong to the active provider. |
| `/auto` | Restore automatic Pilot Router routing (clears the tier pin). |
| `/goal [objective]` | Set a goal the agent keeps working on turn after turn until a judge model says it is done. `/goal` shows it; `/goal pause`, `resume` and `clear` control it; `--max-turns N` (default 20) and `--budget-tokens N` bound it. Gateway mode only; see [Session goals](sessions.md#session-goals). |
| `/rollback [list \| diff <n> [path] \| <n> [path] --yes]` | List this session's file checkpoints (taken before file-changing tool calls), diff one against the workspace, or restore it (the whole workspace or one path; restoring needs `--yes` and snapshots the current state first, so it can be undone). Gateway and `--standalone` modes; channels may list and diff but not restore. See [File Checkpoints and Rollback](tools-and-sandbox.md#file-checkpoints-and-rollback). |
| `/permissions [ask \| auto \| bypass \| default \| status]` | Show or set this session's [permission mode](approvals-and-permissions.md#permission-modes) (`/elevated` is the same command). `default` (or `reset`, or the older `off` / `restricted`) clears it so `permissions.mode` applies. The older words still work: `on` and `manual` mean `ask`, `full` means `bypass`. In a chat channel it works only in your own direct message with the bot (`ask`, `auto`, `default`, `status`; never `bypass`, never above `permissions.mode`) and is refused anywhere else; see [Your own direct message](approvals-and-permissions.md#your-own-direct-message). |
| `/help` | List the commands available on the current surface. |
| `/exit` / `/quit` | Leave the REPL. |

Router tier commands (`/c0` … `/c3`, `/auto`) are available in both gateway
and `--standalone` modes. Tiers not present in your `[agentos_router]`
config are rejected with a readable error. In `--standalone` mode the
router must be enabled in config; otherwise the command reports
"Pilot Router is disabled or unavailable."

A tier pin you set is **sticky**: it holds every turn until you clear it with
`/auto` (or the process ends). It does not time out. Pin `/c3` and forget, and
every later turn keeps paying for `c3` — check `/status` if you are unsure what
is in force. This differs from the routing the model may pick for itself
mid-turn, which still lapses on its own after ten idle minutes.

`/use` pins a model that is not one of your four configured tiers. It is a
separate verb from `/model`, whose argument filters the model listing — `/model
gpt` shows you the gpt models, `/use gpt-5.6-terra` switches to one. Because
every turn runs through the single configured `llm.provider` (a tier's
`provider` field is metadata, not a client selector), only that provider's
models can be pinned; anything else is refused at the point of choosing rather
than failing on the next turn. A directly-named model rides on the default tier,
inheriting its thinking level and pricing baseline — settings a bare model id
does not carry.

While a pin is in force the model's own `router_control` tool is withdrawn, so
it cannot route around your choice. Two exceptions are worth knowing:

- **Image turns.** A turn with an image attachment is routed to a vision-capable
  tier before pins are consulted, so it runs on that tier, not your pinned one.
  The Web UI flags such a turn.
- **Large context.** A pinned turn skips the large-context tier floor. If the
  conversation outgrows the pinned model's context window, the turn fails at the
  provider rather than being quietly upgraded. Pin a larger tier, or run `/auto`.

### Assistant label and session chrome

The assistant speaker label shown on the `◢` marker and the pre-token
waiting row defaults to `agentos`. Override it with the
`AGENTOS_ASSISTANT_LABEL` environment variable — the value is read once at
startup and used by every renderer, so it stays consistent across the
streamed reply marker, the waiting header, and the queued-turn marker.

```sh
AGENTOS_ASSISTANT_LABEL="Hani" agentos chat
```

The active input row is framed by a top and bottom rule, so the typing
area reads as a distinct box between the transcript and the bottom
toolbar:

```
────────────────────────────────────────
 ◢ you  <your message here>
────────────────────────────────────────
 title · model · [tier:cN]
```

Press `Enter` to submit the current message. Use `Alt+Enter` or
`Shift+Enter` to insert a newline when your terminal reports those modified
keys distinctly; `Ctrl+J` is the portable newline fallback. The input frame
grows with the message up to 10 visible lines, then scrolls internally while
remaining pinned above the bottom toolbar. `Up` and `Down` move between lines
in a multiline draft before moving through chat input history at the first or
last line.

After each reply the empty input shows a suggested next prompt in grey,
followed by `· Tab`. Press `Tab` to take it into the input, then `Enter` to
send it; typing anything else ignores it. Turn it off with
`[sessions] suggest_next = false` (see
[Configuration](configuration.md#suggested-next-prompt)).

The bottom toolbar renders `title · model · [tier:cN]` while typing. The
title comes from `/new <title>` (or is loaded from the gateway on
`/resume`); the tier chip appears only while a Pilot Router hold is
active. `/status` mirrors the same fields plus the active permissions
posture.

**Full-screen surface (default).** `agentos chat` renders the conversation
in a scrollable in-app pane above a permanently-pinned input frame (Claude
Code style), so the frame stays visible while the assistant streams. The
branded welcome screen renders at the top of the pane on launch. `PgUp`/`PgDn`
scroll back through history; the mouse wheel scrolls when the pointer is over
the transcript. New output re-pins to the newest line.

**Select and copy.** Drag with the left mouse button across the transcript
to highlight any span (the selection shows in reverse video); releasing the
button copies the plain text — ANSI styling stripped, CJK width-aware — to
the system clipboard (`pbcopy` on macOS, `wl-copy`/`xclip`/`xsel` on Linux,
`clip` on Windows, OSC 52 escape as a fallback). Click anywhere to clear the
selection. The emulator's own selection gesture (typically `Shift+drag` on
Linux, `Option+drag` in iTerm2) also still works if you prefer it.

**Markdown rendering.** The assistant's streamed reply is styled inline as
it arrives: `#`/`##`/`###` headings render in the brand accent, `>`
quotes get a dimmed bar, `---` becomes a rule, list markers are tinted,
tables keep their pipes aligned, fenced code blocks stream in a uniform
code color (no waiting for the closing fence), and inline spans —
`**bold**`, `*italic*`, `~~strike~~`, inline `` `code` ``, and
`[text](url)` links —
are styled in place. File names, branch names, and other important terms
the model wraps in backticks stand out in the accent color. Reasoning-model
`<think>…</think>` blocks render as a recessive gray-bar, dim-italic region
(the tags themselves are hidden) so the chain-of-thought stays visible but
never competes with the reply. The render is
write-once (no repaint loop), and `NO_COLOR` (or a non-color terminal)
downgrades the stream to plain text so piped output stays greppable.

Input navigation follows the current logical line in multiline drafts:
`Home`/`End` and `Ctrl+A`/`Ctrl+E` move to that line's start/end. On macOS,
`Cmd+Left`/`Cmd+Right` work when the terminal maps those shortcuts to
`Home`/`End`; use `Ctrl+A`/`Ctrl+E` as the portable fallback.

Full-screen is the default for an interactive terminal. Non-TTY / piped
invocations fall back to native scrollback automatically. To force a mode set
`AGENTOS_CHAT_FULLSCREEN`:

```sh
AGENTOS_CHAT_FULLSCREEN=0 agentos chat   # opt out — stream to native scrollback
AGENTOS_CHAT_FULLSCREEN=1 agentos chat   # force full-screen (e.g. under a pipe)
```

One-shot automation:

```sh
agentos agent -m "Review the current directory"
agentos agent --json -m "Return a short machine-readable summary"
agentos agent --workspace /path/to/project --workspace-strict -m "Inspect this repo"
agentos agent --timeout 600 --max-iterations 30 -m "Run a bounded investigation"
```

Useful automation flags:

| Flag | Purpose |
| --- | --- |
| `--workspace` | Set the workspace root. |
| `--workspace-strict` | Restrict read-side file tools (including `pdf`, `image` and audio) to the workspace. Off by default for your own run: reads outside the workspace are allowed. |
| `--workspace-lockdown` | Contain writes to workspace or scratch directory. |
| `--scratch-dir` | Place temporary scripts/logs/candidate patches in a known directory. |
| `--file` / `-f` | Attach a local file; repeat for multiple files. |
| `--unattended` / `--interactive` | Run without a live approval surface (unattended is default). |
| `--stateless` / `--clean-room` | Use clean-room prompt bootstrap. |
| `--stateless-keep-project-rules` | With clean-room bootstrap, keep `AGENTS.md` project rules only. |
| `--no-memory-capture` | Do not write this invocation to durable searchable memory. |
| `--session-id` | Target a specific session key/id for cross-invocation continuity. |
| `--timeout` / `-T` | Set total agent wall-clock timeout in seconds. |
| `--max-iterations` | Bound the model/tool loop. |
| `--iteration-timeout-seconds` | Per-iteration timeout in seconds (one LLM call + tool executions). |
| `--tool-timeout-seconds` | Per-tool execution timeout in seconds. |
| `--request-timeout-seconds` | Single LLM HTTP/streaming request timeout in seconds. |
| `--max-provider-retries` | Bound transient provider retries. |
| `--length-capped-continuations` | Bound automatic continuations after length-limited provider output. |
| `--thinking` | Override reasoning level (off, minimal, low, medium, high, xhigh, adaptive). |
| `--permissions` | [Permission mode](approvals-and-permissions.md#permission-modes) for this run: `ask`, `auto` or `bypass`. Defaults to `AGENTOS_AGENT_PERMISSIONS`, then `permissions.mode`. `on` is accepted as `ask`, `full` as `bypass`. The older `off` and `restricted` are not modes: they still give the run no host shell (under the sandbox when it is on) and print a deprecation warning. `bypass` used to mean what is now `auto`; see [Migrating from the older settings](approvals-and-permissions.md#migrating-from-the-older-settings). |
| `--transcript-path` | Write a JSONL transcript for automation. |
| `--usage-path` | Write usage JSON. |
| `--session-db-path` | Persist session replay across invocations. |
| `--json` | Emit machine-readable JSON output. |

## Version

```sh
agentos --version     # or -V: prints the installed version, nothing else
```

Deliberately cheap (no config load, no gateway probe): the macOS app runs it
at every launch to decide whether the engine it ships needs installing.

## Installer stage protocol

`install.sh` is also the engine installer behind the macOS app, which drives it
stage by stage so it can show real progress and retry one step:

```sh
bash install.sh --manifest            # one JSON line: {"protocol_version":1,"stages":[…]}
bash install.sh --stage uv --json     # run ONE stage; the last stdout line is the result frame
                                      #   {"ok":true|false,"stage":"uv","skipped":bool[,"reason":"…"]}
```

Stages, in order: `prerequisites` (platform, curl/wget, reachability of
github.com and astral.sh), `uv` (download-then-run the astral installer if uv is
missing), `python` (`uv python install 3.12` if needed), `package`
(`uv tool install --force` the version-pinned wheel, then smoke-test the entry
point), `path` (append the uv tool bin dir to the login shell's rc file once),
`complete`. Every `--stage` call is a separate process, each stage body runs in
a subshell so a helper's `exit 1` still yields `{"ok":false}`, and
`--non-interactive` makes a stage that would need input report `skipped:true`
(none do today). A plain `bash install.sh` runs all stages in order as before.

## Upgrade

`agentos upgrade` is the primary upgrade path. It detects how AgentOS was
installed, installs the **published PyPI release** of
`use-agent-os[recommended]`, and — by default — restarts the managed gateway and
**verifies** the running gateway reports the new version before declaring
success (a "successful" upgrade that leaves the daemon on old code is the
common upgrade regret). Like `agentos gateway restart`, it looks at the port the
running gateway listens on, and keeps that port and the host it was started on.
A gateway that `agentos gateway start` started and that no longer answers is restarted too.
When another gateway runs but does not answer there, the upgrade is installed and the command exits 1 instead of
saying that there is nothing to restart.

A running gateway that was started with another `--config` than the one the
upgrade targets is never stopped or restarted. The command names that config,
prints the `agentos gateway restart --config ...` to run and exits 1. On
Windows, where a running gateway keeps the installed files locked, it says so
and exits 1 before it installs anything.

The restart, version check and data check run in a fresh interpreter on the
newly installed code: the `agentos upgrade` process itself still holds the old
release's modules, and importing more of the package after the installer has
replaced the files could mix the two versions. If that step cannot finish, the
new version is still installed — run `agentos gateway restart`, then
`agentos upgrade --verify-data`.

It always targets the release, never a local checkout. To install a checkout,
run `bash scripts/install_source.sh` — that script is the only path that
rebuilds the React control UI (`npm ci && npm run build`) before installing.

```sh
agentos upgrade                 # snapshot, upgrade, restart the gateway, verify
agentos upgrade --check         # is a newer release available? change nothing
agentos upgrade --dry-run       # print the exact command that would run
agentos upgrade --no-restart    # upgrade only; leave the gateway on OLD code
agentos upgrade --source github # install the GitHub release asset, not PyPI
agentos upgrade --timeout 900   # bound the upgrade subprocess (default 600s)
agentos upgrade --verify-data   # only check the state databases
agentos upgrade --restore-snapshot latest   # put the last snapshot back
```

| Flag | Purpose |
| --- | --- |
| `--check` | Ask PyPI and GitHub Releases for a newer release (5s timeout each); offline prints `could not check (offline)`. Changes nothing. `--json` adds `pypi`, `github` and the `source` an upgrade would use. |
| `--dry-run` | Print the upgrade command that would run, whether a snapshot would be taken and whether the gateway would be restarted; touch nothing. |
| `--source` | `auto` (default): PyPI, or the GitHub release wheel when GitHub is ahead or PyPI is unreachable. `pypi` / `github` force one. |
| `--no-snapshot` | Skip the pre-upgrade snapshot (default: taken). |
| `--no-restart` | Upgrade the package but do not restart the gateway. Prints an unmissable warning that it still runs the old version; run `agentos gateway restart` yourself. The data check is skipped too — only a restarted gateway has migrated anything. Without the flag, a gateway the CLI does not manage (desktop app, launchd, systemd, a terminal) is restarted in place over `gateway.restart` rather than skipped. |
| `--timeout` | Upgrade-subprocess timeout in seconds (default 600). On timeout the tool's process group is killed with recovery guidance — never a half-state. |
| `--verify-data` | Run `PRAGMA quick_check` on every SQLite file under `~/.agentos/state/` and exit; nothing else happens. Exit 1 on a problem, naming the last snapshot. |
| `--restore-snapshot DIR\|latest` | Copy a pre-upgrade snapshot back file for file. Refuses while a gateway answers on the port the running gateway listens on (a live database would replay its journal over the restored file). |
| `--config` | Target a specific config file for the gateway restart. |
| `--json` | Machine-readable output. |

### Release sources

Every release is published twice — a wheel on PyPI and the same wheel attached
to the GitHub release the tag created (`install.sh` installs from the latter).
`--source auto` prefers PyPI and falls back to the GitHub asset only when GitHub
is *ahead* (the "PyPI publish failed for this tag" case) or PyPI cannot be
reached; the spec then becomes
`use-agent-os[recommended] @ https://github.com/use-agent-os/agent-os/releases/download/v<version>/use_agent_os-<version>-py3-none-any.whl`,
which `uv tool install` / `pipx install` accept as-is. `AGENTOS_REPOSITORY`
(`owner/name`) points both `install.sh` and the upgrade at a fork.

### Snapshot and data check

Before the installer runs, `config.toml`, `auth.json`, `skills-lock.json` and
every `*.db` / `*.sqlite` under `~/.agentos/state/` are copied into
`~/.agentos/state/snapshots/pre-upgrade-<utc>/` (databases through SQLite's
online-backup API, so a WAL-mode file the gateway is writing still yields a
consistent copy; files over 1 GiB are skipped and listed; `.env` is never
copied). The newest three snapshots are kept.

After the restarted gateway has verifiably reported the new version — and so
has run its config and schema migrations — every state database gets a
`PRAGMA quick_check`. If one fails and there is a snapshot, the managed gateway
is stopped, the snapshot restored, the gateway started again and the check
repeated; the JSON output carries `data` and `restored`. A gateway this command
does not manage is left alone and the exact `--restore-snapshot` command is
printed instead.

### From the Control UI and the desktop app

The web console's update notice (and Settings › Updates) has an **Update now**
button: after a preflight it calls the
`updates.apply` RPC, which spawns `agentos upgrade --json` as a detached job
(it survives the gateway restart it causes) and records progress under
`~/.agentos/state/upgrade_job.{json,log}`; `updates.status` reports
`idle | running | done | failed` plus the log tail and the final JSON, from
whichever gateway process is up. `updates.verifyData` runs the data check on
demand. The macOS app runs `agentos upgrade --json --no-restart` itself,
restarts the gateway it spawned, then confirms the version and data over RPC
(Settings › About).

Per install method:

- **uv tool** — delegated automatically as
  `uv tool install --force --python <running major.minor> "use-agent-os[recommended]"`,
  resolving `uv` to an absolute path over a hardened PATH. `install` rather than `upgrade` is
  load-bearing: `uv tool upgrade` takes only a bare tool name and re-resolves
  whatever uv's receipt recorded, so an install laid down from a checkout
  (`install_source.sh` passes `.`) keeps rebuilding the wheel from the working
  tree — re-packaging whatever `src/agentos/gateway/static/dist/` is on disk,
  because nothing in the upgrade path runs `npm run build`. `--force` is
  required so an already-installed tool is genuinely rebuilt instead of
  no-op'ing, and it also self-heals a stale cache or an orphaned interpreter
  (e.g. after the base Python moves). `--python` pins the rebuilt venv to the
  interpreter already in use, so a forced reinstall never moves a 3.13 install
  onto another version.
- **pipx** — the same shape: `pipx install --force "use-agent-os[recommended]"`.
- **pip / editable / unknown** — not faked: prints the exact manual command
  (e.g. `python -m pip install --upgrade "use-agent-os[recommended]"`) and exits
  with a distinct code. The editable hint points at
  `git pull && bash scripts/install_source.sh`, since an editable install serves
  the control UI straight out of the checkout.
- **portable** (the Windows portable zip's venv, built without pip) — not faked
  either: prints `python -m ensurepip` and then the `python -m pip install
  --upgrade` command, as two lines to run in order.

Extras are always `[recommended]` — the same profile `install_source.sh`
installs by default. Without them the ONNX embedding models and the pilot router
degrade silently at runtime.

When the current install was built from a local directory (detected via PEP 610
`direct_url.json`), the command prints a note naming that directory and
`scripts/install_source.sh` before proceeding. It is informational only: it
never prompts, blocks, or changes the exit code. `--json` reports the same as
`sourceDirectory` (`null` for a release install).

On **Windows** the managed gateway is stopped *before* the installer runs and
started again afterwards. Windows refuses to replace a file a live process holds
open, and the managed gateway runs the tool venv's own interpreter — leaving it
up is what produced `Access is denied` on
`…\uv\tools\use-agent-os\Scripts`, and a half-replaced directory with
`agentos` no longer on PATH. `--no-restart` keeps its promise not to touch the
gateway, so an upgrade with that flag can still hit the lock. POSIX is
unchanged: files are replaced under the running gateway, which is restarted
afterwards.

If the installer is refused anyway, the failure names the recovery instead of
only echoing the installer's error: stop the gateway and close every other
AgentOS process, re-run the printed command from a fresh terminal, and — if
`agentos` is then not found — put uv's tool bin directory back on PATH with
`uv tool update-shell`.

Exit codes: **0** success (upgraded + verified, or `--check`/`--dry-run`);
**3** this install method needs a manual command (printed); **1** the upgrade
failed, timed out, the post-restart version could not be verified, or the data
check failed; **2** an invalid `--source`.

Config migrations run at gateway start and write a timestamped backup before
rewriting any file, so `~/.agentos/` config and data are safe across upgrades.

### Version skew

Commands that talk to the gateway compare the CLI and gateway versions once per
run:

- **Gateway older than the CLI** (normal right after an upgrade, before a
  restart) — prints a warning on stderr, never blocks.
- **Gateway newer than the CLI** (you downgraded the CLI, or drive a newer
  gateway from a stale environment) — **refused**, because a newer gateway may
  have written config with a newer schema. Fix by upgrading the CLI or
  restarting the gateway from this environment; override in an emergency with
  `AGENTOS_ALLOW_VERSION_SKEW=1`.

### Which gateway a command dials

Gateway-connected commands (`cron`, `sessions`, `skills`, `chat`, ...) dial
`AGENTOS_GATEWAY_URL` when it is set, else the host and `port` of the file
`AGENTOS_GATEWAY_CONFIG_PATH` names, else the `port` of the config the gateway
itself loads (`./agentos.toml`, else `config.toml` in the state directory) on
this machine, else `ws://localhost:18791/ws`. The token comes from the same
config, or from `AGENTOS_GATEWAY_TOKEN`.

A config found that way gives the port only. Its `host` is not dialled unless
it is a loopback address (a wildcard bind such as `0.0.0.0` is dialled as
loopback), so an `agentos.toml` in the directory you happen to be in cannot
send your token to another machine. For a gateway bound to another address, or
on another machine, set `AGENTOS_GATEWAY_URL` or `AGENTOS_GATEWAY_CONFIG_PATH`.
A `gateway run --port` override is not written anywhere: point
`AGENTOS_GATEWAY_URL` at a gateway started that way.

### Update notifications

On gateway-connected commands the CLI checks PyPI at most once every 24h and,
if a newer release exists, prints a one-line notice on stderr. Similarly, the Web UI
queries the gateway on connection and, if an update is available, shows an **Update available** badge in the status menu and a dismissible notice linking to Settings › Updates.
The check is suppressed on non-interactive CLI runs (no TTY) and in CI. Control it with:

- `updates.notify = false` in `agentos.toml` (or the setup UI's Finish step) —
  turns the notices off entirely (both CLI and Web UI).
- `AGENTOS_NO_UPDATE_NOTICE=1` — silences it for a single run/session.

See [`configuration.md`](configuration.md#update-notifications).

## Configuration Commands

Provider and router:

```sh
agentos onboard
agentos onboard status
agentos configure provider --provider openrouter --api-key-env OPENROUTER_API_KEY
agentos configure router --router recommended
agentos providers list
agentos providers configure openrouter
agentos providers status
```

`agentos configure router` **without** `--router` (and the router step of
`agentos onboard`) opens a Mode selector: **Local ML — English-optimized
(Pilot)** (default), **Smart routing (LLM-based)**, **Jev cloud classifier
(typesafe.ai, experimental)**, or **Off**. Passing `--router <mode>` is the
non-interactive form: it writes that tier profile and saves without asking
anything. Picking the Jev mode asks for a TypeSafe API key (leave it blank to
use `TYPESAFE_API_KEY` from the env store, set with `agentos env set
TYPESAFE_API_KEY`, which prompts for the value), verifies it with one test
call, and saves. A key typed at the prompt is written to `config.toml` under
`[agentos_router.jev]` (redacted on every public surface, and omitted whenever
it equals `$TYPESAFE_API_KEY`). To skip the wizard entirely:
`agentos config set agentos_router.strategy jev`. Jev sends the current turn
text to typesafe.ai; see
[`features/agentos-router.md`](features/agentos-router.md#the-jev-strategy).

`providers status` includes a `circuit` column with the active provider's
failover circuit-breaker state (`closed`, `half_open`, or `open (42s)`); see
[`providers-and-models.md`](providers-and-models.md#provider-health-circuit-breaker).

`claude_cli` and `codex_cli` run turns on the Claude Code / Codex CLI you are
logged in to, so they take a model and no key:
`agentos configure provider --provider claude_cli --model sonnet`. Each has a
Pilot Router tier profile of its own (`agentos configure router --router
recommended` picks Haiku → Opus for `claude_cli`, GPT-6 Luna → GPT-6.2 Sol for
`codex_cli`). For these,
`providers status --json` adds a `cli` object to the provider's row when it is
the active provider or the one named on the command line: `command`, `found`,
`path`, `version`, `loggedIn` (`null` when the check could not run) and
`loginHint`. `agentos doctor` reports `provider.cli.binary_missing` and
`provider.cli.not_logged_in` from it. See
[`providers-and-models.md`](providers-and-models.md#subscription-cli-providers).

Provider-specific setup examples, including OpenCAP and Surplus Intelligence,
live in [`providers-and-models.md`](providers-and-models.md).

Context history: when a turn ends, its tool results and tool-call arguments
longer than `compaction.history_tool_result_max_chars` are kept for later
turns as head/tail plus a tool-result-store handle (during the turn the model
sees them in full). `0`, the default, means 2% of the model's context window,
clamped to 4,000-12,000 characters:

```sh
agentos config set compaction.history_tool_result_max_chars 20000
```

Coding harnesses (`sessions_spawn(runtime="acp")`) run in the agent workspace
unless the spawn passes a `cwd`; that `cwd` must sit inside the workspace or
under one of `acp.allowed_cwds` (managed worktrees are always allowed). The
workspace suits read-only work; list the project a harness should write in
(the value replaces the whole list, and a refused spawn prints these commands
with the directory filled in; the key is owner-only, so a running gateway
applies it on `config reload`):

```sh
agentos config set acp.allowed_cwds '["~/Code/my-app"]'
agentos config reload
```

A subagent or team member you started at the console or in your own DM sends
its harness's permission prompts to you. To let one agent's harnesses edit and
run commands without asking (they then need `worktree=true` or an
`acp.allowed_cwds` directory, which sets where they start, not what they can
reach), give that agent its own mode. It applies to every chain that runs as
that agent, not only yours. The value is a TOML table that replaces the whole
table; removing the entry reaches existing harness sessions on their next turn:

```sh
agentos config set acp.agent_permission_modes '{ researcher = "approve-all" }'
```

`"auto"` in place of `"approve-all"` keeps one check: a command that cannot be
taken back (`rm`, a force push, `git reset --hard`, ...) is asked about, or
rejected when nobody can answer. A harness of a chain you started yourself
needs no entry in a managed worktree or an `acp.allowed_cwds` directory: there
it follows your permission mode (`auto` under Auto, `approve-all` under Bypass,
your prompts under Ask).

The in-turn compaction summary is an auxiliary side task (`compaction`, the
router's cheapest text tier unless `[auxiliary.tasks.compaction]` names a
model) bounded by `compaction.summary_timeout_seconds` (default 45):

```sh
agentos config set compaction.summary_timeout_seconds 30
```

Once a turn ends with the history at `compaction.proactive_ratio` (default
0.70) of the compaction trigger, the session is compacted in the background
before the next turn, once the session has been idle for
`compaction.proactive_idle_seconds` (default 20; doubled per session, up to
300, after a turn cancels a running summary); `compaction.proactive false`
turns that off. The
trigger's size estimate is calibrated per provider/model against the input
tokens providers report; `compaction.estimate_calibration false` uses the raw
estimate:

```sh
agentos config set compaction.proactive false
agentos config set compaction.proactive_ratio 0.6
agentos config set compaction.proactive_idle_seconds 60
agentos config set compaction.estimate_calibration false
```

Search:

```sh
agentos search list
agentos search status                  # optional provider id: agentos search status brave
agentos search configure duckduckgo
agentos search query "latest AgentOS release"
agentos configure search --search-provider duckduckgo
```

X (Twitter) search — a separate xAI-backed tool, not a `web_search` backend.
With a SuperGrok / X Premium+ subscription, sign in instead of using a key:

```sh
agentos auth login xai      # device-code flow; preferred over XAI_API_KEY
agentos auth status         # account (sub/team/tier) + subscription quota; never prints a token
agentos auth status --no-quota   # local only: skip the call to xAI's usage endpoint
agentos auth logout xai

agentos auth login xai --no-wait --json 2>/dev/null   # start, print link + code, exit
agentos auth login xai --resume --json 2>/dev/null    # exit 0 done, 3 not yet, 1 failed
```

The login is stored per machine (`~/.agentos/auth.json`, or `AGENTOS_AUTH_STORE`):
a Web UI connected to a remote gateway logs that gateway's host in, not yours,
so run `agentos auth status` on the gateway host to see its login. `account`
comes from the token's own claims. `quota` is read from the undocumented
endpoint the Grok CLI uses (`cli-chat-proxy.grok.com/v1/billing?format=credits`)
and is best-effort: `available: false` with an `error` when xAI reports no
subscription quota for the account or the call fails; money fields are US cents.

```sh
agentos onboard catalog x-search
agentos configure x-search --api-key-env XAI_API_KEY
agentos configure x-search --x-search-model grok-4.5 --x-search-reasoning-effort low
agentos configure x-search --no-x-search-enabled
```

The `x_search` tool stays hidden from the agent until an xAI credential is
reachable. See [`x-search.md`](x-search.md).

Image generation:

```sh
agentos configure image --image-provider openai --primary openai/gpt-image-1 --api-key-env OPENAI_API_KEY
agentos configure image --no-image-enabled
```

Memory embedding:

```sh
agentos configure memory --memory-provider local --onnx-dir ~/.agentos/models/embeddings/google-embeddinggemma-300m
agentos configure memory --memory-provider openai --model text-embedding-3-small --api-key-env OPENAI_API_KEY
```

Channels:

Built-in channel types are `discord`, `email`, `slack`, and `telegram`; `agentos
channels types` is the authoritative catalog. On upgrade, config entries for
retired built-in channel types are removed only after AgentOS creates the
normal secure config backup.

Slack webhook entries accept `--field webhook_path=/slack/team-a/events`
when added with `channels add slack`. An omitted or empty field selects the
automatic path: the first enabled webhook account in config order keeps
`/slack/events` regardless of how many other webhook accounts are enabled, so
adding a second account never changes an already-configured account's Request
URL; every other enabled webhook account with no explicit path gets
`/slack/events/<account_name>`. Disabled and Socket Mode entries do not count,
or count as "first". An explicit path takes precedence. Configure each Slack
app's Request URLs to match its path. Duplicate webhook paths with overlapping
HTTP methods are rejected at gateway startup. See
[Slack modes](channels.md#slack-modes).

```sh
agentos channels types
agentos channels describe telegram
agentos channels native-commands telegram
agentos channels native-commands slack --request-url https://agent.example/slack/events
agentos channels add telegram --name personal
agentos channels add email --name inbox \
  --field imap_host=imap.example.com --field imap_username=agent@example.com \
  --field imap_password=<app-password> --field smtp_host=smtp.example.com \
  --field from_address=agent@example.com --field allowed_senders=you@example.com
agentos channels list
agentos channels status
agentos channels pairing list personal
agentos channels pairing approve personal ABCD2345
agentos channels pairing deny personal <telegram-user-id>
agentos channels pairing revoke personal <telegram-user-id>
agentos channels pairing clear-pending personal
agentos channels edit inbox --field allowed_senders=you@example.com
agentos channels edit team --field allowed_user_ids=U012ABCDEF
agentos channels edit my-discord --field pairing_enabled=true
agentos channels pairing approve my-discord ABCD2345
agentos channels logout personal -y
agentos channels enable personal
agentos channels disable personal
agentos channels restart personal
agentos channels start --yes
agentos channels start personal --yes
agentos channels remove personal
```

`agentos channels start [NAME] [--yes] [--json]` starts channels on the
running gateway. Without a name it starts every channel that is not running
and, when the gateway is in safe mode (three unclean boots in five minutes),
leaves it: cron and heartbeat resume too, and the recorded crashes stop
counting. With a name it starts only that channel and keeps safe mode on for
the rest. `agentos channels status` shows each channel's runtime `state`
(`connected`, `disconnected`, `stale-socket`, `stuck`, `retrying`,
`start_failed`, `stopped`, `terminal`, `blocked`), why it is down, and
whether safe mode is on; `--json` adds `last_event_at`, `terminal_reason`,
`start_error`, and the gateway's automatic restart policy with its last
health sweep and sleep/thaw under `health_policy`. A failed automatic restart
is retried with backoff (`retrying`) and later by the sweep; only a
`terminal` channel (bad credentials) or a `blocked` one is never restarted
automatically — fix it with `channels edit`, then `channels restart`.

`native-commands` prints the native platform payload derived from the same
channel command registry used for text `/command` dispatch. Telegram and
Discord menus synchronize when their adapters start. Slack also synchronizes
at startup when its channel entry has `app_id`, a short-lived app configuration
`manifest_token`, and `command_request_url`. Otherwise import the exported
Slack manifest fragment manually; its `--request-url` must point to the
gateway's Slack webhook endpoint.

Telegram direct messages always require pairing. Pairing is binary
(`unpaired`/`paired`), with no admin or owner tier. Groups are disabled by
default and require an explicit group chat ID, a paired sender, and—by
default—a bot mention. Any connected Control client may approve, deny, or
disconnect a pairing.

Discord and Slack admit only the platform user ids in `allowed_user_ids`
and, when `pairing_enabled = true`, senders paired through the same
`agentos channels pairing` commands (codes are issued in DMs). With neither
field set the channel refuses every inbound message, slash command, and
approval button; `agentos doctor` flags it as
`channel.<name>.admission_closed`. `agentos channels pairing …` accepts any
Telegram channel and any Discord or Slack channel with pairing enabled. See
[Sender admission](channels.md#sender-admission).

### Platform-Native Interactive Approvals

Platform-native interactive tool approvals (such as Slack block actions, Telegram inline keyboard callbacks, and Discord message components) let you approve or deny gated tool executions directly using interactive buttons in your messaging app.

For security, interactive approvals are:
- **Where the prompt goes (exec approvals)**: the prompt for a gated tool run is sent to the chat the
  turn came from, and a prompt for a subagent is relayed to its parent's chat, a group included. It
  is **not** limited to direct messages.
- **Who may press it (exec approvals)**: in a direct message, the admitted sender, as before. In a
  group, channel or thread only the person whose message started the turn (a relayed subagent or
  coding-agent prompt: the person whose message started the turn that spawned it, recorded at
  spawn time and inherited by its own children) or a sender listed in that channel entry's
  `setup_approvers` may press Approve or Deny. A later message from someone else in the group does
  not change who may decide a running child's prompts. Anyone else gets a short refusal ("Only
  Alice can approve this.") and the approval stays pending. The prompt names who can approve, in
  plain text. When the requester is unknown (a cron turn, a child spawned by a turn with no one human
  sender, or a child spawned before a gateway restart) only
  `setup_approvers` may decide; with none configured the prompt carries no buttons and says to
  approve in the console.
- **What it shows (exec approvals)**: the tool's name and the command, both as code that they cannot
  close, so nothing an agent writes there reads as AgentOS's own words, a link or a mention. These are
  written as codes: control, format, unassigned and private characters (`\r` for a carriage return,
  `\u202e` for a direction mark), every space but the ordinary one (`\xa0` for a no-break space), and
  the characters that Unicode defines as blank or that are known to be drawn as nothing. That includes
  the joiners that Persian and Hindi use between letters, the signs that stack Khmer and Burmese
  letters, and the selectors and joiners inside an emoji: `❤️` is shown as `❤\ufe0f`. How any other
  character looks depends on the font of the chat app. On Telegram, and in email, backticks are shown
  as they are; on Slack, Discord and Teams three or more in a row are written as `\x60` each, because
  they would end the code block. A message with such a code says so.
- **Long commands (exec approvals)**: a command that does not fit in one message comes in up to eight
  parts, with the buttons under the last. Each part names the approval by a short id and its number,
  and says so when it continues the same line. Two prompts in one chat never mix their parts. A
  longer command is not shown whole: the chat gets the first part and a message with **Deny** only.
  Read and approve it in the web console or the desktop app. If the approval is answered or expires
  while its parts are being sent, the rest is not sent.
- **Setup proposals are DM-only**: the card for an agent's setup proposal goes only to the direct
  message of each `setup_approvers` entry, and a press from anywhere else is refused. See
  [`channels.md`](channels.md#approve-setup-proposals-from-chat).
- **Access Gated**: Each button click/interaction verifies that the clicker's sender ID is admitted by the channel (paired, or listed in `allowed_user_ids` on Discord/Slack). Clicking by an unadmitted user is dropped and rejected.
- **Session Bound** (exec approvals): Approval tokens are strictly bound to their originating chat session key. A click received from a different chat context or user session will mismatch and be ignored. The requester is remembered in memory, so after a gateway restart a pending group prompt can only be decided by a `setup_approvers` sender or in the console.

Raw config (`agentos config`):

```sh
agentos config get                     # dump every key
agentos config get llm.provider
agentos config set port 18791
```

`config set` writes the config file the gateway loads and prints its path:
`AGENTOS_GATEWAY_CONFIG_PATH`, else `agentos.toml` in the current directory,
else `<state dir>/config.toml` (`~/.agentos/config.toml`, or under
`AGENTOS_STATE_DIR`). `--config <path>` names another file. It then says
whether a running gateway applies the key on its own or needs a restart. An
owner-only key (`auth.*`, `acp.allowed_cwds`, `permissions.*`, ...) set while
the gateway runs is written but held: the command says so, and
`agentos config reload` from your own terminal applies it. The value is
validated first, so one the gateway would refuse (`tools.profile bogus`) is
reported as `Invalid value for …` here rather than when the gateway starts. A gateway started with an invalid setting reports each bad
key on one line, naming the environment variable when one supplies it.

A long-lived gateway keeps per-session state in memory — stream replay
buffers, usage scopes, approval elevations. Every one of
those sits behind a shared bounded registry whose ceilings are config keys:

```sh
agentos config set registry_session_max_entries 512
agentos config set registry_cache_max_entries 512
agentos config set registry_cache_ttl_seconds 900
```

`registry_session_max_entries` bounds session-scoped state,
`registry_cache_max_entries` and `registry_cache_ttl_seconds` bound the
time-scoped caches.

Session state is normally dropped the moment a session is deleted, aborted or
completed; the ceiling is the backstop for sessions that never emit a terminal
event. Raise `registry_session_max_entries` on a gateway that runs many
simultaneous sessions.

For Ollama models that do not reliably support native tool calls, set
`tools.enabled = false` in the config file to run in plain-text mode. Keep it
enabled for tool-capable cloud models such as `glm-5.2:cloud`; the Ollama
provider preserves native tool-call history between turns. Ollama is sent the
agent's context window as `num_ctx`, capped at 32768 because Ollama reserves
memory for the whole window up front (its own default is a few thousand tokens
and silently drops the start of a long prompt); set `AGENTOS_OLLAMA_NUM_CTX`
to override it, larger for a big GPU or smaller to fit a small one.

Prompt caching is controlled by `[prompt_cache]`: `mode` (`auto`, `on`,
`off`) and `ttl`. With `ttl = "1h"` Anthropic keeps the cached system prompt
and tool list for an hour instead of five minutes; a cache write then costs
2x the input price instead of 1.25x, which pays off when a session pauses
longer than five minutes between requests:

```sh
agentos config set prompt_cache.ttl 1h
```

Model streams have their own timeouts, read from the environment:
`AGENTOS_LLM_STREAM_CONNECT_TIMEOUT_SECONDS` (default 12),
`AGENTOS_LLM_STREAM_WRITE_TIMEOUT_SECONDS` (default 30) and
`AGENTOS_LLM_STREAM_IDLE_TIMEOUT_SECONDS` (default 120; `0` turns it off). The
idle timeout starts once the model has begun streaming and ends a stream that
then goes silent with a retriable error, instead of waiting for the much
longer per-iteration timeout.

More detail:

- [`configuration.md`](configuration.md)
- [`providers-and-models.md`](providers-and-models.md)
- [`search.md`](search.md)
- [`channels.md`](channels.md)

## Environment Variables

`agentos config` edits the TOML config. `agentos env` edits `~/.agentos/.env`,
which is where OS environment variables live — the credentials skills and
external binaries read, and provider keys you would rather not keep in the
config file.

```sh
agentos env list                       # every variable AgentOS knows about
agentos env list --missing             # only the ones that are not set
agentos env list --category skill      # provider | search | image | audio | memory | skill | custom
agentos env get OPENAI_API_KEY         # state and description, value masked
agentos env get OPENAI_API_KEY --reveal          # asks first; --yes skips it (needed with --json)
agentos env set OPENAI_API_KEY --stdin # value read from stdin
agentos env import GITHUB_TOKEN         # copy from a tool that already has it
agentos env unset OPENAI_API_KEY
agentos env unset OPENAI_API_KEY -y    # skip the confirmation
```

`agentos env import` covers the case where the credential is not really
missing. If you have run `gh auth login`, AgentOS can see that the GitHub CLI
holds a token and copy it in rather than asking you to go find one; `agentos
env list` marks such variables. Nothing is imported without you asking — a
token you granted to another tool is not automatically something an agent
should get. The copy does not follow that tool's own rotation, so re-run the
import after rotating.

Values are never printed unless you ask for them with `--reveal`, which
prompts first. From an agent's session `--reveal` (and the value `env list`
shows for a non-secret) works only for a setting no source calls secret and
whose name does not look like a credential, start with `AGENTOS_` or belong
to the gateway: a skill manifest declaring `secret: false` cannot make
`GITHUB_TOKEN` or another skill's key readable to an agent. Prefer `--stdin` or the interactive prompt over `--value`: a
value passed as a flag lands in your shell history and in the process list.

When the gateway is running, the change applies to it immediately, so a skill
that needed the variable becomes eligible without a restart. When no gateway
is running the file is written directly and the command says the value applies
at next start. Provider keys always need a restart to take full effect,
because the client was constructed at boot with the previous value — the
command tells you when that is the case.

Names that steer subprocess execution (`PATH`, `LD_PRELOAD`, `PYTHONPATH`,
`EDITOR`, …) or AgentOS runtime posture (`AGENTOS_AGENT_PERMISSIONS`,
`AGENTOS_GATEWAY_TOKEN`, `AGENTOS_STATE_DIR`, …) or outbound routing
(`HTTP_PROXY`, `AGENTOS_LLM_PROXY`, `AGENTOS_TRUST_ENV`, … — proxy names in
any casing) are refused, so this surface cannot be
used to widen what the agent is allowed to do. Edit `~/.agentos/.env` by hand
if you genuinely need one of them. Variables already
set that way keep working; only writing through AgentOS is gated.

From an agent's own session (`agentos env` run by the agent's shell, or any
connection the gateway recognizes as an agent's) `set`, `unset` and `import`
accept only an agent-settable name -- a skill's or a built-in tool's declared
credential, such as `FIRECRAWL_API_KEY`, never a skill hot-wallet key -- and
`get --reveal` refuses every secret; anything else fails with `env.protected`. Run the command yourself
for those. See
[What cannot be written through AgentOS](configuration.md#what-cannot-be-written-through-agentos).

What `agentos env list` knows about comes from three places: the setup specs
of providers the runtime can actually drive (a provider catalogued for the
setup UI with no client behind it -- Exa, Perplexity, and a number of LLM
vendors -- contributes nothing, so its key is not offered as "needed"),
built-in tools that read a variable directly (`web_fetch`'s
`FIRECRAWL_API_KEY`), and `requires.env` in installed skill manifests. A skill
entry declared with `required: false` unlocks a feature of the skill when set
-- an extra engine, say -- and its absence does not hide the skill. Anything
present in `.env` that none of those declare is listed as `custom`.

If `agentos env list` reports a variable as coming from `process env`, the
shell that started the gateway exported it and that value wins over the file.
Editing the file will not change anything until the export is removed.

Shell commands the agent runs inherit most of this environment, but not the
gateway token or the sandbox guard switches, and `execute_code` forwards only a
small allowlist plus what a skill declares. See
[Credentials and child processes](configuration.md#credentials-and-child-processes).

Read:

- [`configuration.md`](configuration.md)

## Skills

```sh
agentos skills init <name>
agentos skills init <name> --description "A custom skill description" -t "trigger1" -t "trigger2" --with-script
agentos skills list
agentos skills list --json
agentos skills search pdf
agentos skills view pdf-toolkit
agentos skills install <skill-name>
agentos skills install https://github.com/BankrBot/skills/tree/main/keldrin --source bankr
agentos skills install https://github.com/aeonfun/diel-cloud/tree/main/skills/token-movers --source aeon
agentos skills update --all
agentos skills uninstall <skill-name>
agentos skills publish <path-to-skill>
agentos skills publish <path-to-skill> --repo <owner/repo>
agentos skills tap list
agentos skills tap add <owner/repo>
agentos skills tap remove <owner/repo>
agentos skills learned [--status pending|applied|rejected|undone|all] [--json]
agentos skills learned show <id>
agentos skills learned apply <id>
agentos skills learned reject <id>
agentos skills learned undo <id> [--force]
agentos skills learned preferences [--json]
agentos skills learned preferences enable [--yes] [--json]
agentos skills learned preferences disable [--json]
agentos skills learned preferences clear [--yes] [--json]
agentos skills learned preferences show <id> [--json]
agentos skills learned preferences edit <id> --variant <variant> [--json]
agentos skills learned preferences accept <id> [--yes] [--json]
agentos skills learned preferences dismiss <id> [--json]
agentos skills learned preferences revoke <id> [--json]
agentos skills learned preferences export <id> [--portable] [--output <file>] [--json]
agentos skills stale [--json]
agentos skills archive <name> [--force]
agentos skills restore <name>
agentos skills pin <name> [--unpin]
```

`agentos skills init <name>` initializes a new custom skill template.
- `--description` / `-d` provides a description of the skill.
- `--trigger` / `-t` registers activation trigger terms (repeatable).
- `--target-dir` / `-p` specifies the target parent directory. If omitted, the tool resolves to the highest precedence existing layer directory in the workspace/personal layers list.
- `--with-script` scaffolds an executable script `scripts/run.py` template and entrypoint command configuration.
- `--force` / `-f` forces overwrite of generated files without purging the parent folder.

`agentos skills publish <path-to-skill>` validates the skill directory and
publishes it. `--repo` / `-r <owner/repo>` targets the repository the PR
goes to; a failed publish prints `Failed:` and exits 1.

`agentos skills tap` manages custom skill source repositories (taps) for
teams that keep their own skill catalog: `tap list` shows the registered
taps, `tap add <owner/repo>` registers one, `tap remove <owner/repo>`
removes it. See [`features/skills.md`](features/skills.md#manage-skill-sources).

`agentos skills learned` lists what the background learning review proposed
(default: drafts awaiting a decision; ids can be abbreviated to a unique
prefix). `apply` writes the change through the same checks the `memory` and
skill tools use and keeps the previous version; `undo` puts it back (it refuses
when the skill was edited afterwards unless `--force`); `reject` discards a
draft. `agentos skills stale` lists local skills unused past
`[learning.curator] stale_days`; `archive` moves one to
`<state>/skills-archive` (only stale ones unless `--force`), `restore` moves
the newest archive back, and `pin` exempts a skill from archiving. These work
on files, with or without a gateway. See
[`features/skills.md`](features/skills.md#learned-skills-and-the-curator).

`agentos skills learned preferences` is opt-in learning of preferences you
repeat across conversations. It is separate from the review above: it makes no
model call, and the review's `[learning] mode` (including `auto`) never applies
one. It is off until you run `enable`. While it is on, the gateway checks what
you typed in your own turns: a proved console, desktop or CLI connection, or
your verified direct message, in a private session. It matches that text against
a fixed English/Vietnamese catalog: `workflow.review_before_merge` (`required`),
`reporting.style` (`concise`, `bullets`) and `reporting.language` (`vi`, `en`).
Quoted text, code and negated requests do not count. Nor do queued, merged,
cron, subagent, other-session, webhook or API turns, or the assistant's or
tools' text.

When one variant has been seen in 3 separate conversations of the same agent,
you get one pending suggestion with the count and a reason. The bare command
shows status, suggestions and what was declined. `show` prints the variants
and the exact sentence that would be added. `edit --variant` picks another
catalog variant; free text is never accepted.

After you `accept`, the catalog sentence is added as an `## Owner Preferences`
section of the system prompt. It applies to your own turns in private sessions
of that agent, and only while learning is on. It is never written to `USER.md`
and never sent as a message. `dismiss` and `revoke` stop the suggestion for good
(until `clear`). `disable` stops counting, drops counts and open suggestions,
and stops applying accepted ones (it keeps them for a later `enable`, which
lists them before it asks). `clear` deletes `<state>/learning/preferences.json`;
the empty `preferences.json.lock` beside it holds no data and stays.

The file holds salted session hashes, at most 8 per variant and 32 agents. It
never holds message text or session ids. `enable` and `accept` ask for
confirmation from an interactive terminal and refuse inside an agent turn;
`clear` and `edit` also refuse inside one. If the suggestions or accepted
preferences change while `enable` or `accept` waits for your answer, it changes
nothing and asks you to run it again, so what you confirmed is what applies.

Beyond the catalog, the same turns are read with a small action grammar. Each
clause of your request (split at commas and at `then`, `and`, `sau đó`,
`rồi`, …) becomes at most one `verb:object` token from a fixed English/Vietnamese
list. The verbs are `delegate`, `plan`, `research`, `write`, `fix`, `test`,
`review`, `feedback`, `update`, `summarize` and `commit`. The objects are
`code`, `tests`, `docs`, `plan`, `task` and `result`. So "Delegate the coding to
Codex, then review it and give feedback" and "Giao việc code cho Codex, sau đó
xem lại rồi góp ý" both read as `delegate:code`, `review:result`,
`feedback:result`. Questions, negated, quoted and catalog requests give no
token, and no other word is kept. For each conversation the last 6 tokens are
kept under its session hash (at most 16 conversations per agent), so a sequence
spread over several turns counts as well. At most 64 patterns are counted per
agent.

These patterns produce three new kinds of suggestion, each after 3 separate
conversations of the same agent:

- **`behavior`**: one action. Its variants are `offer` (the default) and
  `always`.
- **`workflow`**: an ordered run of 2 to 4 actions. Only the longest run is
  suggested, never the parts inside it. Its variants are `ordered` (the
  default), `confirm` (check with you before each step) and `suggest`.
- **`correction`**: after you accepted one variant or workflow, you keep asking
  for another (bullets instead of concise, or a different set of steps that
  starts the same way). It shows `supersedes` (the accepted id) and replaces
  that item only when you `accept` it. A replaced workflow is not suggested
  again. `dismiss` keeps the accepted item and stops the correction from
  coming back. `revoke` on the accepted item removes a correction still
  waiting to replace it (a workflow's new steps may later come back as a plain
  `workflow` suggestion).

At most 16 suggestions (corrections included) wait for review per agent. Past
that nothing new is suggested; counting goes on, and a held-back suggestion
appears the next time it is seen after you decide one.

What an accepted item adds is a sentence built from fixed templates, and the
`Owner Preferences` section says these sentences never change what needs your
approval. `edit --variant` picks one of the item's listed variants; it never
takes free text.

`export <id>` prints a workflow's skill draft, or writes it with `--output` to a
new file. It never overwrites a file and never writes a `SKILL.md`. The draft is
markdown built only from the fixed list. Its frontmatter sets
`disable-model-invocation: true`, and it is never installed or run: install it
yourself if you want it.

Some skill validators reject `disable-model-invocation`. For those,
`export <id> --portable` writes the same steps with only `name` and
`description` in the frontmatter, under the same rules (stdout or a new file,
never a `SKILL.md`, never installed or run). It works only for a workflow you
have accepted; a pending one is refused, so nothing you have not reviewed is
exported this way. Without the guard, installing the file by hand may let an
agent invoke it automatically: the command prints that warning (on stderr when
the skill goes to stdout; as `warning` with `"portable": true` in `--json`,
where the markdown is `skill`). The default export is unchanged.

The console reviews the same state over two owner-only RPC methods:

- `learning.preferences.list {}` returns
  `{enabled, activatedAt, revision, items, suppressed}`.
- `learning.preferences.update {action, id?, variant?, confirmed: true, revision}`
  takes `action` `enable|disable|clear|accept|dismiss|revoke|edit` and returns
  the same shape.

A connection the gateway recognizes as an agent's, or one that proved no
operator standing, is refused with `learning.operator_required`. Every change
needs `confirmed: true` and the `revision` from the list call. A changed state
is refused with `learning.stale_revision`, and nothing is written. Unknown
fields are refused too, so there is no free-text instruction. A paired device
reads with its session but must sign `update`. Items carry `kind`
(`preference|behavior|workflow|correction`), and may also carry `steps`,
`supersedes` and `draft`.

The `skills list` table is unchanged: name, layer, eligible, description.
`--json` carries more, and now reports the same facts the Web UI shows for the
same skill instead of a separate, thinner answer:

| Key | What it says |
| --- | --- |
| `layer` | where the files are — `bundled`, `managed`, `personal`, `project`, `workspace`, `extra` |
| `acquisition` | how the skill got there: `kind` is `shipped`, `hub`, or `local`, plus `source_id`, `author`, `identifier`, `version`, `installed_at`, `source_trust`, `scan_verdict`, `registry_verdict`, `policy_decision`, and the `removable` / `updatable` booleans |
| `publisher` | `{id, name, url, logo}`, all empty strings when the skill is unbranded. Only publishers on an allowlist inside AgentOS resolve to a name; a skill cannot brand itself by writing one into its manifest |
| `provenance` | unchanged, and independent of `publisher` — where the text came from and under what licence |
| `status` | `ready`, `needs_setup`, or `not_declared`, alongside a `disabled` boolean and a `status_detail` line |

`acquisition.removable` is the honest answer to "can `agentos skills uninstall`
remove this", not a restatement of the layer: a hub install whose recorded path
no longer matches the configured `skills.managed_dir` reports `false`, while
`updatable` stays `true` because an update re-fetches by identifier.

`status` answers "can this run". `ready` means the manifest declared
requirements **and** every one is satisfied; `not_declared` means there was no
`requires:` block to check. Both run — the split records only whether AgentOS
verified anything, which is why the Web UI shows them under one **Ready**
count and leaves the distinction to `status_detail`. `needs_setup` covers a
missing binary, a missing required env var, a wrong OS, and a skill switched
off via `skills.disabled` / `skills.enabled`; only the `disabled` boolean tells
the last one apart, and it is the only one no install will fix.

A required env var must be **non-blank** to count. `export ORACLE_KEY=` leaves
the variable set but empty, which no API key, token, or path survives, so it
reports as missing rather than as satisfied.

`acquisition.author` is an attribution string, not an identity. It is whatever
the catalog row credited — a handle a publisher chose — so it passes through no
allowlist and must never be rendered with a logo or read as a trust signal;
`publisher` is the only field that answers "who vouches for this". It is empty
only when it would repeat the resolved brand, so a partner skill is credited
once rather than twice — a *different* credit survives. That is the
wallet-published case: a skill written from a wallet on bankr.bot but named in
the wheel's user-skill allowlist carries Bankr's `publisher` and the author's
handle (e.g. `@igoryuzo`) as its `author`.

There is deliberately **no `availability` key** in CLI output. Whether the
agent is currently being offered a skill depends on a chat session's tool
surface, which a CLI process does not have; the gateway's `skills.list` and the
Web UI answer that instead. An absent key means "not computed", not "not
offered".

Read:

- [`features/skills.md`](features/skills.md)

## Sessions and History

```sh
agentos sessions list
agentos sessions list --search api-refactor    # match name, key, subject or model
agentos sessions list --agent main --status done   # also --channel, --since
agentos sessions show <session-key>
agentos sessions rename <session-key> "api-refactor"
agentos sessions rename <session-key> --clear  # drop the custom name
agentos sessions pin <session-key>             # keep it in the Pinned section
agentos sessions unpin <session-key>
agentos sessions resume <session-key>
agentos sessions abort <session-key>
agentos sessions export <session-key> --format md --output notes.md
agentos sessions export <session-key> --format json   # no --output: writes <session-key>.json
agentos sessions delete <session-key> -y
```

Every filter on `sessions list` runs client-side over the recent history rather
than over the page `--limit` would show, so `--limit` bounds how many matches
are printed, not how far back the filter looks.

Run from an agent's shell, these commands reach only that agent's own
session and the sessions it spawned: `list` shows those, and `show`, `abort`,
`rename`, `pin`, `delete` and the rest refuse any other session with
`FORBIDDEN`. So do the chat's `/usage` totals, `agentos cron` (its own
agent's jobs on those sessions or created there; no `--agent` of another,
no `main` target), `agentos memory` (its own agent's memory; `--agent` of
another is refused) and `agentos acp sessions` (which then leaves out each
harness's process id and working directory); `agentos chat` there chats in a
new session filed under the agent's own. A terminal opened while an agent command was
running reaches no session until it reconnects after the command ends (or use
the desktop app or a paired device). See
[Sessions an agent's connection reaches](http-api.md#sessions-an-agents-connection-reaches).

`sessions delete` removes the whole conversation from the session store, also
the part before a `/reset`. The backup file a reset wrote under
`~/.agentos/session-archive/` stays.

`sessions delete` also removes the session's derived memory index document
(when session indexing is on), so memory search stops returning it. What the
session taught the agent stays in memory; `agentos memory forget --session`
removes that.

`sessions resume`, `delete` and `export` exit 1 when the gateway cannot be
reached and 2 when it does not know the session. `delete` also exits 1 when the
session could not be removed, `export` when the file could not be written.

Sessions are auto-named. `rename` gives one a human-readable label that shows
up in `sessions list`, in the chat toolbar, and in the Web UI Sessions list, and
that `--search`, `resume`, and `show` all accept in place of the key. Inside a
chat, `/rename <name>` does the same for the session you are in (no name
clears it). Names are trimmed, collapsed to one line, and capped at 120
characters.

`pin` puts a session in the **Pinned** section at the top of the session list
in the Web UI and the desktop app; `unpin` takes it out. Both accept the key, a
short session id or the session's name, and `--json`. The pin is stored on the
gateway, so every client shows the same Pinned section. Pinning does not count
as activity: the session keeps its place in time. In chat, asking the agent
("pin this session", "pin the session called api-refactor") does the same
through the `session_pin` tool.

## File checkpoints

```sh
agentos checkpoints list                        # newest first, numbered; --session KEY, --workspace PATH, --json
agentos checkpoints diff 2                      # what changed since checkpoint 2 (or its short id); optional PATH
agentos checkpoints restore 2                   # asks first; --yes skips the prompt; optional PATH limits it
agentos checkpoints prune                       # apply [checkpoints] retention_days / max_per_workspace
```

AgentOS snapshots the workspace into a shadow git store before the first
file-changing tool call of each turn. `restore` writes the checkpoint back and
removes files created since, after saving the current state as a new checkpoint
(`restore` that one to undo it). The numbers are positions in the filtered
`list`, so pass the same `--session`/`--workspace` to `diff` and `restore`.
Settings: [`[checkpoints]`](configuration.md#file-checkpoints); behavior and
limits: [File Checkpoints and Rollback](tools-and-sandbox.md#file-checkpoints-and-rollback).

## ACP coding harnesses

```sh
agentos acp list                                   # every harness, launch source, missing CLIs
agentos acp list --json
agentos acp doctor                                 # check every harness on this machine
agentos acp doctor claude --probe                  # also spawn it and run ACP initialize (30 s cap)
agentos acp run claude "Summarize this repo" --cwd ~/code/app
agentos acp run codex "Fix the failing test" --permissions approve-all --oneshot
agentos acp run claude "Keep going" --resume <acp-session-id>
agentos acp run gemini "Explain src/" --mode read-only --json
agentos acp sessions                               # gateway sessions, else stored records
agentos acp cancel agent:main:acp:1a2b3c4d
agentos acp close agent:main:acp:1a2b3c4d --discard
```

`run` is for your own terminal: inside an agent session (an agent's shell, a
scheduled job or its script, another harness) it exits 1 with
`ACP_AGENT_SESSION`. A scheduled job reaches a harness through its grant
instead (`agentos cron add|update --acp`).

`list` and `doctor` ask the running gateway (`acp.agents`, `acp.doctor`) and
fall back to this machine's config and `PATH` when no gateway answers;
`--local` skips the gateway. `doctor <id>` exits 1 when that harness cannot
launch. `run` needs no gateway: it starts the harness itself, streams the
reply to stdout, prints progress and a `Stats:` line (runtime, tokens, cost
when the harness reports it) to stderr, and exits 1 on an error or refusal,
130 when cancelled. Options: `--cwd` (default: current directory), `--mode`
(ACP session mode id the harness offers), `--oneshot` (discard the resume
record afterwards), `--resume <acp-session-id>`, `--model`, `--timeout`
seconds (default `[acp] turn_timeout_s`), `--permissions approve-reads`
(default: reads allowed, everything else rejected) `| approve-all |
deny-all`, `--verbose`, `--json` (one result object, no live text). Harness
questions are declined. `sessions` falls back to `<state>/acp/sessions/`
when the gateway is down; `cancel` and `close` need the gateway and the full
session key (an unknown or non-ACP key is an error and exits non-zero). `cancel`
stops the running turn and drops queued ones; the session stays usable.
`close` ends the session for good (later turns are refused with
`ACP_SESSION_CLOSED`; a finished `oneshot` session, by contrast, stays
resumable), and `--discard` also deletes the resume record. Every command
takes `--config <path>` except `cancel`/`close`.

Read: [`acp-agents.md`](acp-agents.md)

## Image Flows

```sh
agentos flows list                                   # saved flows, newest first
agentos flows show "Lighthouse study"                # nodes, links, public inputs
agentos flows nodes                                  # node types
agentos flows models                                 # image models, which have a key, prices
agentos flows run "Lighthouse study" --input prompt="a red fox in snow" --input count=2
agentos flows run flw_2af4f4b5 --to n2 --json        # only up to node n2; JSON summary
agentos flows run flw_2af4f4b5 --no-wait             # queue it and print the run id
agentos flows runs "Lighthouse study" --limit 10     # recent runs (all flows without an argument)
agentos flows stop run_0123456789ab
```

Every command talks to the running gateway over the `flows.*` RPC, so a run
started here shows up live in the desktop's Flows editor (`origin: cli`).
`show`, `run` and `runs` take a flow id or its exact name (ids win; two
flows with one name are refused). `--input name=value` overrides a public
input only (`show` lists them); numbers and toggles take their string form.
`run` waits (`--timeout`, default 600 s) and prints the status, `n/m` nodes,
how many were cached, the cost against the estimate and the saved PNG
paths; it exits 0 when the run is done, 1 when it failed, was cancelled or
is still going at the timeout (it keeps running), and 2 for an input the
engine refuses (unknown flow or input, a graph with errors: each node error
is printed). `--json` prints one summary object; errors are a JSON envelope
on stderr. `models` names the missing key for every unavailable model
(`SURPLUS_API_KEY`, `OPENROUTER_API_KEY`, `OPENAI_API_KEY`).

`run` and `stop` spend or change things, so from an agent's shell the
gateway refuses them (`flows.operator_required`); agents use the `flow_run`
tool, which asks for approval above `[flows].agent_cost_limit_usd` (default
$0.50), e.g. `agentos config set flows.agent_cost_limit_usd 1.00`.

Read: [`flows.md`](flows.md)

## Wallets and trading

```sh
agentos wallet status
agentos wallet setup [--mode auto|manual]   # once; default: [trading] unlock_mode (auto = password kept in ~/.agentos/wallets/unlock.key)
agentos wallet setup --mode manual          # or: unlock per gateway session, keys only in RAM
agentos wallet mode manual|auto             # switch later; manual deletes the stored password (logged)
agentos wallet unlock / lock                # lock holds until unlock, in auto mode and across restarts: nothing signs, DCA buys and trading triggers wait
agentos wallet create --label main
agentos wallet import --label cold --private-key-stdin < key.txt
agentos wallet import --label cold --keystore wallet.json
agentos wallet export <addr> --keystore --out backup.json   # a new owner-only file (0600 / user-only ACL); an existing path is refused
agentos wallet export <addr> --private-key   # prints the raw key; always asks the vault password
agentos wallet list / rename <addr> <label> / primary <addr> / remove <addr> --yes|-y   # remove also stops the wallet's DCA mandates, triggers and brackets (re-importing the key revives none)
agentos wallet balances [<addr>] [--chain base|robinhood] [--refresh] [--hidden] [--json]   # ledger view; --refresh re-reads the chain first (throttled to once per 10 s per wallet); --hidden lists junk tokens too

agentos trade status                        # swap route, chains, limits, vault state; --json adds syncKind (why a sync runs: background, requested, initial), catchUp (the downtime catch-up sweep's progress while it runs: chainId, wallet, from/latest blocks, scannedUpTo, pct; null otherwise), ledgerRepair ("full sync required") after a ledger repair migration, and per chain rpcUsage: what the engine sent that chain since the gateway started (since in ms; per lane requests, calls, failed (no answer, HTTP >= 400 or a non-JSON body; a JSON-RPC error is not counted), methods = calls by method; rpc = the configured endpoint, read = the public node the bulk balance read tries first; null until the engine has used the chain; never a URL), and per chain authPausedUntil/authPauseReason: the refused-key pause while it runs (when the background sync asks again, in ms, and the refusal; both null when no pause is running)
agentos trade probe                         # is the swap route (the AgentOS DEX) reachable? (--json exits 1 when not ok)
agentos trade tokens --chain robinhood AAPL # search; verified Stock Tokens are marked ✓
agentos trade quote --chain base --in ETH --out USDC (--amount 0.01 | --usd 5) [--wallet <addr>] [--slippage <pct>]
agentos trade swap  --chain base --in ETH --out USDC --amount 0.01 --wait [--wait-seconds 1..900] [--slippage <pct>]
agentos trade swap  --chain base --in ETH --out USDC --usd 5     # "$5 of ETH": the engine sizes it at the current price
agentos trade swap  --chain robinhood --in ETH --out <addr> --amount 0.01 --wallet <a> --wallet <b>   # Robinhood Chain: --amount (no native USD price yet → --usd may answer trading.unpriced); bare USDC resolves to lookalikes there, use the verified address
agentos trade swap  --chain base --in USDC --out ETH --amount 20 --all-wallets --note "DCA" [--as-agent]   # the daily cap is per wallet: this spends up to N caps
agentos trade swap  --chain base --in USDC --out ETH --amount 20 --client-id dca-eth-$(date +%Y%m%dT%H%M)   # idempotency key: one id per intended order, the same id on every retry; minute resolution so sub-daily jobs never collide
agentos trade swap  --chain base --in ETH --out USDC --amount 0.01 --expected-out-raw <quote.expectedOutRaw> --min-out-raw <quote.minOutRaw>   # pin the fill to the quote shown; worse than 2× slippage → trading.price_moved
agentos trade orders [--status awaiting_approval] [--wallet <addr>] [--kind swap|send|revoke|bridge|lp_collect|lp_remove|lp_add] [--limit N]
agentos trade order <id> --wait --wait-seconds 600 / reject <id> [--reason <text>]   # --wait-seconds without --wait returns at once; a parked multisend leg also lists every leg of its batch
agentos trade approve <id> [--yes] [--json]   # owner-only: shows the order in full (token contracts + verified mark, full recipient and wallet, chain, value; a multisend leg lists EVERY leg and the total — one approval runs them all), then asks; --yes skips the question and is required with --json or when stdin is not a terminal (exit 2 otherwise); sends the digest of what was shown, so an order that changed meanwhile is refused (trading.approval_changed)
agentos trade send --chain base --token USDC --to <addr> --amount 25 [--wallet <addr>] [--note <text>] [--client-id <id>] [--wait] [--wait-seconds 1..900] [--as-agent]
agentos trade send --chain base --token ETH --to <a> --to <b> --usd 5        # multisend: one batch, $5 of ETH to each
agentos trade send --chain base --token USDC --to <a>=10 --to <b>=20 --file recipients.txt   # ADDR=AMOUNT per --to; file lines 'ADDR' or 'ADDR,AMOUNT'
agentos trade allowances [--chain base|robinhood] [--wallet <addr>] [--full] [--wait/--no-wait] [--wait-seconds 1..3600]   # live ERC-20 allowances, spender labels, exposure; every listed amount is read live; the Approval logs that find the pairs are re-read at most once a minute per wallet and chain (--full rescans from the wallet's start at once); --wait polls until the scan has caught up
agentos trade revoke --chain base --token <addr> --spender <addr> [--wallet <addr>] [--note <text>] [--wait] [--wait-seconds 1..900]   # approve(spender, 0)
agentos trade bridge quote  --chain base --to-chain robinhood --token ETH (--amount 0.01 | --usd 20 | --pct 50) [--wallet <addr>] [--json]   # AgentOS DEX bridge (Relay or Across, whichever delivers more): what arrives on the other chain, fees, the bridge chosen, whether it would wait
agentos trade bridge create --chain base --to-chain robinhood --token USDC --amount 25 [--wallet <addr>] [--note <text>] [--client-id <id>] [--wait] [--wait-seconds 1..900] [--as-agent] [--json]   # ETH↔ETH or USDC↔USDG, both directions; from an agent it always waits for approval; confirmed = funds landed on the destination
agentos trade bridge status <orderId|requestId> [--json]   # the deposit, the bridge's fill on the other chain, the final status
agentos trade decode --chain base <txhash> / --data <0x…> [--to <addr>]   # what a transaction called and what moved
agentos trade network [--fresh]             # head block, block age, gas, RPC latency and health per chain
agentos trade lp pool <token|TOKEN/QUOTE|poolId> [--chain base|robinhood] [--quote <token>] [--fee <tier>] [--json] [--no-card]   # Uniswap V4: a token's deepest pool (or the one on --fee) — reserves, TVL, mcap, launcher, LP lock, biggest ranges
agentos trade lp ranges <token|TOKEN/QUOTE|poolId> [--chain base|robinhood] [--quote <token>] [--fee <tier>] [--json] [--no-card]   # the pool's liquidity spread over price / market-cap ranges
agentos trade lp position <tokenId> --chain base|robinhood [--json] [--no-card]        # one position NFT: range, in/out of range, principal, uncollected fees
agentos trade lp positions [--wallet <addr|label>]… [--chain base|robinhood]… [--all] [--budget-seconds N] [--json] [--no-card]   # every V4 position of the vault's wallets (or --wallet), out of range first; ≤ 50 rows, totals over all; answers within 25 s (--budget-seconds 5-300), partial if cut short
agentos trade lp collect <tokenId> --chain base|robinhood [--allow-empty] [--note <text>] [--client-id <id>] [--wait] [--wait-seconds 1..900] [--json] [--no-card]   # collect a vault position's fees; always waits for approval
agentos trade lp remove <tokenId> --chain base|robinhood [--pct 100] [--slippage 1] [--note …] [--client-id …] [--wait …] [--json] [--no-card]   # take liquidity (and every fee) out; --pct 100 burns the NFT
agentos trade lp add <token|TOKEN/QUOTE|poolId> --chain base|robinhood [--quote <token>] [--fee <tier>] (--usd X | --amount-base A [--amount-quote B]) [--range mcap:2M-10M|pct:20|above[:20]|below[:20]|full|ticks:LO:HI] [--to-position <tokenId>] [--wallet <addr|label>] [--slippage 1] [--note …] [--client-id …] [--wait …] [--json] [--no-card]   # mint a position (or top one up); default range pct:20
agentos trade markets <token> [--chain base|robinhood] [--side all|quote|base] [--min-tvl 10000] [--limit 50] [--lookalikes] [--deep] [--json] [--no-card]   # every pool the token trades in, on every DEX: tokens priced in it, and it priced in others; default chain robinhood
agentos trade dca create <token> --usd X --every 30m|2h|1d|1w|<seconds> (--cap X | --runs N | both) [--max-price X] [--quote <token>] [--chain base|robinhood] [--wallet <addr|label>] [--slippage 1] [--name <text>] [--start now|next] [--json] [--no-card]   # DCA mandate: the engine buys on schedule under a hard cap; from an agent it waits for approval
agentos trade dca list [--all] [--wallet <addr|label>] [--json] [--no-card]   # live mandates (awaiting approval, active, paused); --all adds completed/stopped/rejected/expired
agentos trade dca show <id> [--json] [--no-card]            # one mandate: schedule, progress, avg buy vs price now, recent runs
agentos trade dca approve <id> [--yes] / reject <id> [--reason <text>] [--json] [--no-card]   # owner-only; approve shows the mandate (token contracts, wallet, slippage) and asks first; the approve is refused (`trading.approval_changed`) if it changed after it was shown; --yes skips it and is required with --json or when stdin is not a terminal (exit 2 otherwise)
agentos trade dca pause <id> / resume <id> / stop <id> [--reason <text>] [--json] [--no-card]   # owner-only; stop is final
agentos trade dca run <id> [--wait] [--wait-seconds 1..900] [--json] [--no-card]   # buy now (owner-only); the next scheduled buy does not move
agentos trade dca update <id> [--usd X] [--cap X] [--runs N] [--every 12h] [--max-price X] [--name <text>] [--json] [--no-card]   # owner-only; --runs 0 / --max-price 0 remove the limit
agentos trade trigger create <token> (--below <price|pct%> | --above <price|pct%> | --trail <pct>) (--sell (--pct 50 | --amount 0.05 | --usd 100) | --buy --usd 50 | --alert) [--quote <token>] [--chain base|robinhood] [--wallet <addr|label>] [--slippage 1] [--name <text>] [--for 30m|2h|1d|1w|<seconds>] [--json] [--no-card]   # price trigger: the engine watches the price and fires once; from an agent it waits for approval; --quote defaults to the chain's USDC (the native coin when the token is USDC)
agentos trade trigger list [--all] [--wallet <addr|label>] [--json] [--no-card]   # live triggers (awaiting approval, armed, triggered, paused); --all adds done/stopped/rejected/expired
agentos trade trigger show <id> [--json] [--no-card]            # one trigger: condition, price now and distance, size, checks, recent fires, result
agentos trade trigger approve <id> [--yes] / reject <id> [--reason <text>] [--json] [--no-card]   # owner-only; approve shows the trigger and asks first; the approve is refused (`trading.approval_changed`) if it changed after it was shown; --yes skips it and is required with --json or when stdin is not a terminal (exit 2 otherwise)
agentos trade trigger pause <id> / resume <id> / stop <id> [--reason <text>] [--json] [--no-card]   # owner-only; stop is final
agentos trade trigger fire <id> [--wait] [--wait-seconds 1..900] [--json] [--no-card]   # fire now whatever the price (owner-only)
agentos trade protect <token> --tp <price|pct%> (--sl <price|pct%> | --trail <pct>) [--pct 100 | --amount 0.05 | --usd 100] [--tp-pct 50] [--alert] [--quote <token>] [--chain base|robinhood] [--wallet <addr|label>] [--slippage 1] [--name <text>] [--for 30m|2h|1d|1w|<seconds>] [--json] [--no-card]   # bracket: a take-profit and a stop-loss on one position, whichever fires first stops the other; default the whole position (--pct 100); from an agent it waits for one approval
agentos trade bracket list [--all] [--wallet <addr|label>] [--json] [--no-card]   # live brackets (awaiting approval, armed, triggered, paused); --all adds done/stopped/rejected/expired
agentos trade bracket show <id> [--json] [--no-card]            # one bracket: both lines with the price now between them, upside/downside, reward:risk, size, each leg's checks, fires, result
agentos trade bracket approve <id> [--yes] / reject <id> [--reason <text>] [--json] [--no-card]   # owner-only; acts on both legs; approve shows the bracket and asks first; the approve is refused (`trading.approval_changed`) if it changed after it was shown; --yes skips it and is required with --json or when stdin is not a terminal (exit 2 otherwise)
agentos trade bracket pause <id> / resume <id> / stop <id> [--reason <text>] [--json] [--no-card]   # owner-only; both legs; stop is final
agentos trade bracket fire <id> [--leg tp|sl] [--wait] [--wait-seconds 1..900] [--json] [--no-card]   # fire one leg now (default the nearer one), the other goes on hold (owner-only)
agentos trade history [--wallet <addr>] [--chain base|robinhood] [--kind swap|deposit|withdraw|gas|approval|lp_collect|lp_remove|lp_add] [--limit N] [--hidden]
agentos trade portfolio [--wallet <addr>] [--hidden]   # holdings, cost basis, realized + unrealized PnL (dust under $0.10 is listed, not counted); --hidden lists junk tokens too
agentos trade hide --chain base <addr> / unhide --chain base <addr>   # your call on a token's visibility; the engine never reverses it
agentos trade sync [--wallet <addr>] [--full]   # re-read the chain into the ledger; --full rebuilds it (owner-only) — run it once after an upgrade when `trade status` shows ledgerRepair
agentos trade limits [<addr>]               # guardrails + today's agent spend (default: the primary wallet)
```

Every command takes `--json`. On success the JSON is on stdout; on failure
stdout is empty and stderr carries `{"error": {"code": "…", "message": "…"}}`.
Exit codes: 1 = gateway or provider error (`GATEWAY_UNAVAILABLE`,
`trading.*`), 2 = bad input (`INVALID_ARGUMENT` — e.g. `--amount` and `--pct`
together, `--pct` outside `(0, 100]` — `TOKEN_NOT_FOUND`, `TOKEN_UNVERIFIED`,
`TOKEN_AMBIGUOUS`, `CONFIRMATION_REQUIRED`), 3 = conflict (`CONFLICT`,
`VERSION_SKEW`).

Wallets live in the engine's **vault** (`~/.agentos/wallets/`, keystore v3
files encrypted with one vault password). `auto` mode keeps the password in
`unlock.key` (mode 0600), sealed under a key kept elsewhere, so the gateway
unlocks at boot and the agent can sign unattended; `manual` mode keeps keys
only in the gateway's memory after `agentos wallet unlock`. Where the sealing
key lives decides who can open `unlock.key`: a gateway you start from a
terminal keeps it in a 0600 file outside `~/.agentos`, which any process
running as you can read; a gateway the macOS desktop app starts gets it from
the app, which keeps it in the keychain, and moves an existing vault onto it
(`unlockKeyProtection: sealed:handoff` in `agentos wallet status --json`).
Such a vault does not unlock by itself in a gateway started without the app:
run `agentos wallet unlock` there. A backup of your home directory made before
the move still holds the previous key file beside the `unlock.key` it opens:
treat such a backup as holding the vault password. Export
always asks the vault password. Passwords are read from a hidden prompt or
`AGENTOS_WALLET_PASSWORD` (`AGENTOS_KEYSTORE_PASSWORD` for an imported
keystore) — never from the command line.

Swaps run on Base (8453) and Robinhood Chain (4663) through the
**AgentOS DEX** (served at `https://agg.useagentos.dev`), the only swap
provider. It needs no key and no account: one GET returns the price *and* the
unsigned calldata, including the ERC-20 approval when one is needed. It never
signs and never broadcasts — your wallet does both — and it charges 20 bps on
the swap, reported back in the quote. It quotes two liquidity sources, 0x and
Uniswap, and the engine picks between them per pair; there is no provider to
choose and no API key to configure.

0x refuses the tokenised stocks (AAPL, TSLA, NVDA, SPY and the rest on
Robinhood Chain, AAPLc and the rest on Base) for legal reasons
(`trading.token_not_tradeable`), so when either side of a pair is one the
engine asks the AgentOS DEX for its **Uniswap** source instead
(`source=uniswap`) — `quote`, `swap`, DCA runs, trigger fires and bracket
legs alike. No Uniswap API key is needed. If that source cannot take the
pair, the DEX's own error is returned. ETH, WETH and USDG trade normally
there.
Robinhood Chain has no native USD price feed yet, so `--usd` may be refused
with `trading.unpriced` (size with `--amount`), and the bare symbol `USDC`
resolves to unverified lookalikes there (`TOKEN_UNVERIFIED`): use an
address `agentos trade tokens --chain robinhood …` marks `verified: true`.

`--in`/`--out` take `ETH`, an address, or a symbol; a symbol must resolve to
exactly one *verified* token or the command exits 2 (`TOKEN_AMBIGUOUS`,
`TOKEN_UNVERIFIED`, `TOKEN_NOT_FOUND`). Amounts are human units; `--pct`
accepts fractions, and `--pct 100` on ETH keeps about 0.001 ETH back for
gas. A quote does not check balance or gas — the swap does
(`trading.insufficient_balance`) — and carries `expiresAt` (about 20 s).

Guardrails apply to **agent-initiated** swaps, and the **gateway** decides
who is an agent: a shell spawned by an agent turn carries an agent token
(`AGENTOS_AGENT_TOKEN`), a `cron --script` job carries one too, any
connection opened while an agent shell is running counts as the agent's,
and a connection that presents nothing is the agent's as well. You, the gateway
owner, prove it is you with a secret: the desktop app hands the gateway one at
spawn, and the gateway writes its own to
`~/.agentos/wallets/operator.secret` (mode 0600, rotated at every boot). The
CLI reads that file on its own when `AGENTOS_AGENT_TOKEN` is not set and the
gateway is local. Against a gateway on another machine the gateway token is
the proof: a control WebSocket that authenticates with it from a
non-loopback address (the desktop app in External mode, the web console, a
remote CLI) is yours, unless it also presents an agent token. The
address is the socket's own peer, never an `X-Forwarded-For` claim, so a
process on the gateway's own host (which dials loopback) never counts as
you by the token alone. An agent-bound connection is an agent whatever it declares
(`--as-agent` only forces the agent rules for a person). For the agent: an
order above `trading.approval_threshold_usd` (default 100; not applied to
the buys and fires of an approved DCA mandate, trigger or bracket, whose
approval covers their size) or above
`trading.agent_max_price_impact_pct` (default 5; "price impact" is the
price vs reference, venue fee and feed skew included; an order worth at most
`trading.agent_price_impact_floor_usd`, default 1, skips that check) waits as
`awaiting_approval` for `trading.approval_ttl_seconds` (15 minutes); an
order that would push a wallet past `trading.daily_cap_usd` (default 1,000
per wallet per calendar day — `--all-wallets` spends up to N caps — with an
order counted as max(in, out) in USD — an order whose sell side has no
feed price is unpriced and waits, whatever the token it buys is worth —
orders in flight included; 0 switches agent swaps off) is
rejected, `expectedOutRaw` or not; `--slippage` above `trading.agent_max_slippage_pct` (default 5) is
refused with `trading.slippage_too_high`. `agentos trade approve` /
`reject`, `hide` / `unhide`, `sync --full` and every
vault command except `status`, `list` and `balances` fail from an agent's
connection with `trading.operator_required`; `config set` on any `trading.`
key is refused from an agent too (the gateway rejects the write as an
invalid request). Those are the user's actions, in the app or their own
terminal. `wallet status` and `trade status` leave out `vaultPath` for an
agent. Swaps typed by a person are neither queued nor capped; if the price
moves more than twice the slippage between quote and send they fail with
`trading.price_moved` instead. `swap` also accepts the quote's
`expectedOutRaw` / `minOutRaw` (`--expected-out-raw`, `--min-out-raw`) and
refuses with `trading.price_moved` when the fill would be more than 2× the
slippage worse than that quote. `--wait --wait-seconds N` blocks until each
order settles (`confirmed`, `failed`, `rejected`, `expired`) or N seconds
pass; `--wait-seconds` alone, without `--wait`, returns at once. A
`submitted` order survives a gateway restart and is marked `failed` after 6
hours without a receipt. On Base and Robinhood Chain the first receipt a node
serves can be a preconfirmation whose `l1Fee` is provisional, so every order
kind (swap, send, revoke, approval, LP write) is settled from the receipt
re-read once the head is past its block (up to 15 s; if that never happens
the first one is used and `trading.receipt_provisional` is logged). `--client-id <id>` on `swap` and `send` is an
idempotency key: a second call with the same id returns the existing order
instead of placing another, so a retry after a timeout cannot trade twice
— one id per intended order, the same id on every retry of it. After
upgrading, if `agentos trade status --json` shows `ledgerRepair`, run
`agentos trade sync --full` once. A swap's target and the
approval's spender are pinned to the contracts the desk knows for the
provider (a quote naming any other address is refused, not signed); the gas
limit is the provider's or the estimate plus 20 %, and the order is refused
up front when the wallet cannot cover value plus gas at the quoted fee.
`--note` is stored as shown to the approver: control and bidi characters
are dropped, whitespace collapses, and it is cut at 240 characters.

Sends and revokes share the order pipeline (`kind` is `swap`, `send` or
`revoke`). A send moves ETH by value or an ERC-20 by `transfer`, one plain
transaction per recipient; several `--to` (up to 200, from flags or a
`--file`) make one **batch** with a shared `batchId` that is judged,
approved, rejected and reported as one. Guardrails differ from swaps on
purpose: an **agent-initiated** send or revoke always waits for the user's
approval — there is no threshold under which the agent sends alone — while
the daily cap still counts the batch's total; a send typed by a person runs
at once. Each leg is booked as a `withdraw` entry under its order.
`trade bridge` moves ETH or the USD stable (USDC on Base, USDG on Robinhood Chain)
to the other chain through the AgentOS DEX, which asks Relay and Across and
quotes the one that delivers more: it is judged like a send (an agent's
always waits for approval and counts toward the cap), the engine re-quotes
the same bridge right before signing and sends only a call to the pinned
AgentOS bridge contract, decoded and checked against the order,
the deposit is a `withdraw` on the origin chain and the fill a `deposit` on
the destination, and the order stays `submitted` until that fill lands
([`bridge.md`](bridge.md)). `trade
allowances` scans the wallet's own `Approval` logs incrementally, reads
every remembered (token, spender) allowance live, and shows what is at
stake (`exposureUsd` = the smaller of the allowance and the balance, in
dollars); `trade revoke` sends `approve(spender, 0)`. `trade decode` names
the function behind a hash or calldata (ERC-20, WETH, Permit2 and the
Uniswap routers are known; anything else is reported as its selector, never
guessed) and lists the receipt's transfers and approvals with token
metadata; `tx.gasWei` is what the sender paid, the L1 data fee (`tx.l1FeeWei`)
included on Base and Robinhood Chain. `trade network` reads each chain's head block and gas and flags a
head older than a minute — the sign of an RPC that is behind.

`trade lp` reads Uniswap V4 liquidity on Base and Robinhood Chain and never
signs anything, so every form is allowed from an agent's connection
(gateway methods `trading.lp.pool`, `trading.lp.ranges`, `trading.lp.position`,
`trading.lp.positions`). Reads use the engine's RPCs (`trading.rpc_urls`) and
the V4 library bundled with the `senior-unilp-manager` skill. `<token>` is an
address or a symbol the engine resolves on that chain; with no `--chain`,
`pool` and `ranges` try Base, then Robinhood Chain. A token's pools are found
through the launchpad registries (Clanker, Liquid, Doppler), the hook-less
fee tiers and — where the chain's public node serves full-history logs, as
Robinhood Chain's does — the PoolManager's `Initialize` log, which also finds
pools at unconventional fees. A log request that times out or hits a rate
limit is asked once more and, for pool discovery, then searched over the last
2,000,000 blocks only (the card says so and is partial); every pool found is
remembered per token, so a later failed log request still finds it. Only an
explicit span refusal is remembered (for ten minutes) as "this node will not
serve full history". The one shown is the deepest: pools with active
liquidity before empty ones, pairs against the chain's quote assets (WETH,
ETH, USDC, USDG) before other pairs, then by TVL; liquidity comes from the
tick bitmap. A poolId's PoolKey is recovered the same ways; when none works
the error is `trading.lp.pool_key_unknown` — pass the token instead.
`pool`, `ranges` and `add` take a pair as `TOKEN/QUOTE` (`ETH/USDC`) or as a
token with `--quote USDC` (RPC `quote`; both at once must agree), and
`--fee <tier>` (RPC `feePct`) to pick a fee tier among the pair's pools: a
percent (`0.05`, `0.05%`, `0.3`, `1`), V4's own units — any whole number of
100 or more, hundredths of a bip (`500` = 0.05 %, `3000` = 0.3 %) — or
`dynamic`. Several pools on that tier (other hooks or tick spacings): the
deepest wins. Naming a tier also derives its hook-less pools at the usual
tick spacings, so an unusual tier is found where a node serves no logs. No
pool on the tier is `trading.lp.not_found`, whose message and
`details.tiers` name the tiers that do exist (`no 0.05% Uniswap V4 pool for
BONER/USDG on Robinhood Chain; tiers that exist: 0.3%, 1%`); a poolId on a
different tier than `--fee` is `trading.invalid`. "ETH/USDC 0.05 %" is
`trade lp add ETH --quote USDC --fee 0.05 …` (or `add ETH/USDC --fee 0.05`).
`positions` without `--wallet` covers every wallet in the vault on both
chains; `--chain` may be repeated (`--chain base --chain robinhood`), while
`pool`, `ranges` and `position` take one and refuse a repeat with
`INVALID_ARGUMENT`. `--wallet` may name any address (read-only), but a token contract
there fails with `trading.lp.not_a_wallet` and names the `trade lp pool`
command to use instead. Closed positions are left out unless `--all`. A
card lists at most 50 positions (out of range first, then by value) while
its totals cover every position found. The scan usually takes under 15 s
and never much more than its budget — 25 s by default, `--budget-seconds`
(5–300) to change it: when the budget runs out the search stops, the card is
`partialScan` and a warning names what was not read (the indexer's remaining
pages, Transfer logs before a block) and how many of each wallet's positions
were found; `totals.count` is everything found. A wallet holding more than 60
distinct tokens has USD prices looked up only for the chain's quote assets,
the listed rows' tokens and the most-held others (up to 60); every other
position is valued at its own pool's price, and a warning says so.
With `--json`, the JSON is the first line of stdout; unless `--no-card` is
also given, the result is written to `lp-cards/<kind>-…json` in the working
directory (the 20 newest cards there are kept) and the last line on stdout is
`publish_artifact path=<file> mime=application/vnd.agentos.lp+json` (run from an
agent's shell, followed by ` nonce=<value>` from `AGENTOS_INLINE_ARTIFACT_NONCE`), which
that shell turns into a card in the chat. Without `--json` the command
prints a table and writes nothing. An error writes no card; with `--json`
every error, including a bad or missing option, is `{"error": {"code", …}}`
on stderr, and input errors (`INVALID_ARGUMENT`, `trading.invalid`,
`trading.lp.not_a_wallet`, `trading.lp.pool_key_unknown`) exit 2. The
payload is specified in [`lp-cards.md`](lp-cards.md); every card also echoes
`request: {kind, params}` — the `trading.lp.<kind>` call that re-reads it.

`trade markets` lists **every pool a token trades in, on every DEX** the
chain has, in two sections: *priced in NVDA* (the token is the pool's quote
asset — `AI/NVDA` on Bankr, `ORBIO/NVDA` on Pons) and *NVDA priced in* (the
token is the base — `NVDA/USDG`, `NVDA/WETH`). It is read-only and allowed
from an agent (gateway method `trading.markets`), and it is the one `trade`
command whose `--chain` defaults to **robinhood**. Pools come from
GeckoTerminal (the only listing with both sides; 20 a page, 5 pages by
default, 10 with `--deep`, read in bursts of five and cached for 120 s per
token — a cold read takes 20–60 s because GeckoTerminal's edge caches a
page only after the first request, a warm one about a second), enriched by
DexScreener; for a Stock Token the card also carries the
Chainlink oracle price (`oracle`, with `stale`/`paused`) and each `base` row
its premium against it. Rows under `--min-tvl` (default $10k) and
**lookalikes** — a counterparty that borrows a Stock Token's symbol or name
at another address — are dropped and counted (`--lookalikes` shows them,
flagged). Each section is sorted by TVL; `viaUniswap` marks the pools the
Uniswap route can use. A rate limit stops paging and the card says
`partial`; no page at all is `trading.markets.unavailable`. The counts line
also says how many rows `--limit` cut (`· 12 more over the limit`), and
`counts.pageCapHit` tells a client when `--deep` would show more. Human output is
the token line (price, oracle, premium), one table per section
(`PAIR DEX TVL VOL 24H PRICE IN <TOKEN> AGE FLAGS`, flags `uni`, `stock`,
`lookalike`; the base section's ratio column is `IN QUOTE`, the token priced
in each row's counterparty) and a counts line. With `--json` the payload goes to stdout, the
card to `markets-cards/markets-<symbol>-<stamp>.json` (20 newest kept) with
the `publish_artifact … mime=application/vnd.agentos.markets+json` line last
on stdout, unless `--no-card`; errors are the `{"error": …}` envelope on
stderr, exit 1, and write no card. The payload is specified in
[`markets.md`](markets.md).

`trade lp collect|remove|add` change a Uniswap V4 position of a vault wallet
through the same order pipeline as a swap or a send (gateway methods
`trading.lp.collect`, `trading.lp.remove`, `trading.lp.add`; the contract is
[`lp-write.md`](lp-write.md)). Each creates **one order that always waits for
approval** — from an agent or from you, whatever the amount — which is then
approved in the app or with `trade approve <id>`. The engine plans the call
with the `senior-unilp-manager` skill's V4 encoders, simulates it from the
wallet (`eth_simulateV1`, with any pending approvals run first; a node
without it gets `eth_call`), and refuses a call that would revert with
`trading.simulation_failed`. On approval it re-reads the pool: an `add` whose
required amounts now exceed the approved maxima, or a `remove` whose amounts
fall below the approved minimums, fails with `trading.price_moved`; the
deadline is the latest block's timestamp + 600 s, set then. An `add` first
approves exactly what it may pull — `ERC20.approve(Permit2, max)` and
`Permit2.approve(token, PositionManager, max, now + 30 min)`, each only when
short — never an unlimited amount. `collect` is a zero-liquidity decrease (no
slippage); `remove --pct N` takes N % of the liquidity with minimums `--slippage`
(default 1 %) under today's amounts, plus every uncollected fee, and 100
burns the NFT; `add` takes `--usd` (split between the two sides as the range
needs at today's price) or token amounts (`--amount-base` and/or
`--amount-quote`; the binding one wins), `--range` `mcap:LO-HI` (`2M`,
`2.5m`, `750k`, `1e6`), `pct:N` (± N % around the price), `above[:N]`
(one-sided, all base token: from just above the price up N %), `below[:N]`
(one-sided, all quote token: from just below the price down N %; N defaults
to 20 for both, and the band is snapped to the tick spacing and kept off the
current tick, so `plan.oneSided` is `base` / `quote`), `full` or
`ticks:LO:HI` (multiples of the tick spacing) — default `pct:20` — and
`--to-position` to top up an existing position instead of minting (with
`--to-position`, a `--quote`/`--fee` given must describe that position's
pool, else `trading.invalid`). `collect` on a position whose uncollected
fees read as zero on both sides is refused with
`trading.lp.nothing_to_collect` — it would only pay gas — unless
`--allow-empty` (RPC `allowEmpty: true`). Nothing
is swapped for you: a wallet short of a side the range needs is refused with
`trading.insufficient_balance` naming that side (a range entirely above or
below the price needs only one token). The position must belong to a vault
wallet (`trading.lp.not_owner`) and hold liquidity
(`trading.lp.position_closed`). An agent's `add` counts toward the daily cap;
`collect` and `remove` do not. The output is `{"order": …}` like `trade
revoke`, with `order.plan` (the LpPlan) and, once confirmed, `received`,
`spent` and a mint's new `tokenId`; `--wait` blocks until the order is
decided and settled. With `--json`, a confirmed order is followed by the
refreshed card — `lp position` (after a burn, the wallet's `lp positions`) —
written to `lp-cards/` and announced by the `publish_artifact` line, the last
on stdout, unless `--no-card`. Input errors (`trading.invalid`,
`trading.lp.range_invalid`, `trading.lp.not_owner`,
`trading.lp.position_closed`, `trading.lp.nothing_to_collect`,
`trading.lp.not_found`) exit 2; everything
else exits 1. The ledger books a confirmed write as `lp_collect`,
`lp_remove` or `lp_add` entries, one per token moved.

`trade dca` manages **DCA mandates**: a recurring buy the engine owns and
runs itself — `create ETH --usd 10 --every 1d --cap 300` buys $10 of ETH
with the chain's USDC every day until $300 is spent (gateway methods
`trading.dca.create|get|list|approve|reject|pause|resume|stop|run|update`;
the contract is [`dca.md`](dca.md)). The cap, the run count and the schedule
are rows in the ledger, enforced by the engine; every buy is an ordinary swap
order (guardrails, daily cap, ledger; no per-order approval threshold, the
mandate's approval covers the size) with the mandate's
id and a `DCA ETH · buy 3/30` note, and no agent turn is spent on it.
`--every` takes `30m`, `2h`, `1d`, `1w` or a plain number of seconds
(minimum 60); `create` needs `--cap`, `--runs` or both (the cap defaults to
`--usd × --runs`); `--quote` defaults to the chain's USDC and is required
on Robinhood Chain; `--max-price` skips a buy while the token's price is
above it (no price known → skipped too); `--start next` puts the first buy
one interval after activation instead of at once. A mandate created from an
agent's shell always answers `status: "awaiting_approval"` and expires after
24 h without a decision; yours starts `active`. `create`, `list` and `show`
are allowed from an agent; `approve`, `reject`, `pause`, `resume`, `stop`,
`run` and `update` are the user's and answer `trading.operator_required` to
an agent. Three skipped (balance, daily cap) or failed buys in a row pause
the mandate; `resume` does not make up missed buys. `update --every`
re-anchors the schedule at now; lowering `--cap` below what is spent
completes the mandate. `run --wait` waits for the order it placed (like
`swap --wait`) and prints the mandate again once it settled. With `--json`
the payload is the first line of stdout and, unless `--no-card`, it is
written to `dca-cards/<mandate|mandates>-<id|live|all>-<utc stamp>.json`
(the 20 newest kept) and announced by the last line,
`publish_artifact path=<file> mime=application/vnd.agentos.dca+json`;
without `--json` a mandate prints as a panel and `list` as a table. Input
and state errors (`INVALID_ARGUMENT`, `trading.dca.invalid`,
`trading.dca.bad_state`, `trading.dca.not_found`, `trading.invalid`,
`trading.token_not_found`) exit 2; everything else exits 1; under `--json`
every error is `{"error": …}` on stderr and writes no card.

`trade trigger` manages **price triggers**: a conditional order the engine
watches and fires by itself — `create ETH --sell --pct 50 --below 3800` sells
half the wallet's ETH for USDC once ETH is at or under $3,800, `--buy --usd
50 --below 3500` buys the dip, `--sell --pct 100 --trail 10` is a trailing
stop 10 % under the highest price since arming, and `--alert --above 5000`
only notifies you (gateway methods
`trading.trigger.create|get|list|approve|reject|pause|resume|stop|fire`; the
contract is [`triggers.md`](triggers.md)). Pass exactly one condition
(`--below`, `--above`, `--trail`) and one action: `--sell` with exactly one
size (`--pct` of the balance at fire time, a token `--amount`, or `--usd`),
`--buy` with `--usd`, or `--alert` with none; a wrong combination exits 2
before anything is sent. `--below`/`--above` take a USD price (`3800`) or a
percent of the price now (`--below -10%` or `10%`, `--above +15%` or `15%`),
resolved to a price when the trigger is created. The engine checks the price
every tick (60 s) and fires only after the condition held on two checks in a
row; an unknown price never fires. A sell or buy is one ordinary swap order
(guardrails, daily cap, ledger; no per-order approval threshold, the
trigger's approval covers the size) with the trigger's id and
a `Stop-loss ETH · fired at $3,790` note; a fire that cannot act (nothing to
sell, not enough USDC) pauses the trigger, and three failed fires in a row
pause it too. `--for` (`30m`, `2h`, `1d`, `1w` or seconds, minimum 60) lets
it expire unreached; without it the trigger stays until it fires or you stop
it. A trigger created from an agent's shell always answers `status:
"awaiting_approval"` and expires after 24 h without a decision; yours is
`armed` at once. `create`, `list` and `show` are allowed from an agent;
`approve`, `reject`, `pause`, `resume`, `stop` and `fire` are the user's and
answer `trading.operator_required` to an agent. `fire --wait` waits for the
order it placed and prints the trigger again once it settled. With `--json`
the payload is the first line of stdout and, unless `--no-card`, it is
written to `trigger-cards/<trigger|triggers>-<id|live|all>-<utc stamp>.json`
(the 20 newest kept) and announced by the last line,
`publish_artifact path=<file> mime=application/vnd.agentos.trigger+json`;
without `--json` a trigger prints as a panel and `list` as a table. Input
and state errors (`INVALID_ARGUMENT`, `trading.trigger.invalid`,
`trading.trigger.bad_state`, `trading.trigger.not_found`, `trading.invalid`,
`trading.token_not_found`) exit 2; everything else exits 1; under `--json`
every error is `{"error": …}` on stderr and writes no card.

`trade protect` creates a **bracket**: a take-profit and a stop-loss on one
position, whichever fires first stops the other (one cancels the other) —
`protect ETH --tp +20% --sl -10%` sells all of the wallet's ETH for USDC once
ETH is 20 % up or 10 % down, `--tp 4560 --sl 3420` uses prices, `--trail 10`
makes the stop a trailing stop, `--tp-pct 50` takes profit on half and lets
the stop guard the rest, and `--alert` is a range alert that only notifies
you when the price leaves the range; `trade bracket list|show|approve|reject|
pause|resume|stop|fire` manages one (gateway methods
`trading.bracket.create|get|list|approve|reject|pause|resume|stop|fire`; the
contract is [`brackets.md`](brackets.md)). `--tp` is required (a price, or
`+20%`/`20%` over the price now) with exactly one of `--sl` (a price, or
`-10%`/`10%` under it) or `--trail`; pass at most one size (`--pct`,
`--amount`, `--usd`; none is `--pct 100`); `--tp-pct` needs `--pct` (or the
default) and may not exceed it; `--alert` takes no size; a wrong combination,
or a take-profit price not above the stop price, exits 2 before anything is
sent. The two legs are ordinary price triggers with the trigger's checks
(two ticks in a row, guardrails, daily cap); while one
leg's order is open the other is on hold, a filled leg stops the other, and a
failed fire releases it. A bracket created from an agent's shell always
answers `status: "awaiting_approval"` and one approval arms both legs; yours
is `armed` at once. `create` (`protect`), `list` and `show` are allowed from
an agent; `approve`, `reject`, `pause`, `resume`, `stop` and `fire` are the
user's and answer `trading.operator_required` to an agent. `fire` fires the
`--leg` given or the nearer one; `fire --wait` waits for its order and prints
the bracket again once it settled. The legs do not appear in `trade trigger
list` and refuse the `trade trigger` writes. With `--json` the payload is the
first line of stdout and, unless `--no-card`, it is written to
`trigger-cards/<bracket|brackets>-<id|live|all>-<utc stamp>.json` (the 20
newest trigger and bracket cards kept) and announced by the last line,
`publish_artifact path=<file> mime=application/vnd.agentos.trigger+json`;
without `--json` a bracket prints as a panel and `list` as a table. Input and
state errors (`INVALID_ARGUMENT`, `trading.bracket.invalid`,
`trading.bracket.bad_state`, `trading.bracket.not_found`, `trading.invalid`,
`trading.token_not_found`) exit 2; everything else exits 1; under `--json`
every error is `{"error": …}` on stderr and writes no card.

`[trading]` config keys (each also an environment variable with the
`AGENTOS_TRADING_` prefix): `enabled`, `aggregator_base_url` (default
`https://agg.useagentos.dev`), `aggregator_trusted_spenders` (list of 0x
addresses, default empty: contracts an aggregator quote may name as the
approval spender and swap or bridge target on top of the built-in AgentOS
Router, 0x AllowanceHolder and AgentOS bridge contract; added, never replacing them; mixed case must pass its
EIP-55 checksum; set it as a JSON list of the verified addresses, e.g.
`'["0x…"]'`), `rpc_urls` (chain id → JSON-RPC URL; the wallet sync's bulk ERC-20
balance read still tries the chain's public node first),
`approval_threshold_usd`, `daily_cap_usd` (0 = agent swaps off),
`approval_ttl_seconds`, `agent_max_price_impact_pct`,
`agent_price_impact_floor_usd` (orders worth at most this skip the impact
ceiling; 0 = none do), `agent_max_slippage_pct`, `default_slippage_pct` (unset = provider auto),
`unlock_mode` (`auto` | `manual`; the default for `wallet setup` without
`--mode`, and with `manual` the vault never reads or writes `unlock.key`:
auto setup or `wallet mode auto` is refused, `wallet.unlock_mode_policy`, and
a stored password from an earlier auto vault is ignored until
`agentos wallet mode manual` deletes it), `sync_interval_seconds`,
`price_ttl_seconds`. A change applied without a restart (`config set`,
`agentos config reload`) is what the engine's own loop enforces from its next
tick: `enabled = false` stops DCA buys and trigger fires and refuses to sign
anything, an order already waiting for approval included, and a new cap or
price-impact ceiling judges the next automated buy.

Read: [`features/trading.md`](features/trading.md)

## Memory

```sh
agentos memory status --deep --agent main --json
agentos memory index --force --agent main
agentos memory list --source all
agentos memory ingest /path/to/docs
agentos memory curated get --target memory
agentos memory curated add "Important project convention"
agentos memory curated remove "Important project convention"
agentos memory search "preference"
agentos memory show <path>
agentos memory embedding-download
agentos memory raw-fallbacks list
agentos memory raw-fallbacks show <path>
agentos memory recall status [--session <session-key>] [--show-block] [--json]
agentos memory recall pause --session <session-key>
agentos memory recall resume --session <session-key>
agentos memory forget --session <id-or-key> [--session ...] [--agent <id>] [--dry-run] [--json]
```

Without `--agent` no agent is named and the gateway picks: `main` from your
own terminal, the agent's own from an agent's shell (where another `--agent`
is refused).

`memory recall status` shows the `[memory.recall]` settings, paused sessions,
and the last proactive-recall outcome per session (or for one session with
`--session`); `--show-block` prints the fenced block that was injected.
When the deep lane ran, the outcome also names its model, the provider, and
the rule that chose it (`env`, `auxiliary_task`, `memory_recall`,
`session_model`, `agent_model`, `router_hold`, `llm`, or an auxiliary
fallback). The same values are in `--json` as `deepProvider` / `deepModel` /
`deepModelRule`.
`pause` / `resume` switch proactive recall off and on for one session only;
the switch lives in the gateway until it restarts and does not change
`[memory.recall] enabled`.

`agentos config set <key> <value>` says whether a running
gateway applies the key on its own or needs a restart; `[memory.recall]` and
`[memory.nudge]` apply without one.

`memory status --json` also counts, for `MEMORY.md` and `USER.md`, the
entries whose origin is recorded (`tracked`) and those without one
(`untracked`).

`memory forget` removes what the selected sessions taught the agent: curated
entries with any origin from them (an entry that also came from other
sessions is removed whole and listed as `mixed`), note blocks they saved where
every copy of that text in the note is theirs (an edited, extended or shared
block is listed as `unmatched`, reason `changed` or `ambiguous`, and left
alone) and their session index documents. The sessions are then kept out of
indexing; what could not be removed keeps its lineage, so running the forget
again retries it. One forget runs at a time per agent. A selector is a full
session id (that transcript) or a full session key (every transcript under
it, including later ones); a prefix never matches. An unresolved selector changes nothing and exits 2; a report with
`errors` exits 1. Transcripts, turn-capture files, checkpoints and untracked
or hand-edited text are not removed; the report's `notCovered` says so.

Read: [`features/memory.md`](features/memory.md)

## Durable Agents and Scheduling

```sh
agentos agents list
agentos agents add research --name Research --workspace /path/to/research --model gpt-5.4-mini --description "research agent"
# Omit both flags to inherit gateway routing. --model alone uses the gateway provider.
# An explicit provider requires a model and bypasses gateway routing and fallbacks.
agentos agents add analyst --provider ollama --model qwen3:8b
agentos agents add writer --skills summarize,docx   # offer only these skills ("" = none; default: all)
agentos agents delete research -f
agentos agents add ops --bind telegram:personal:group=-1001234567890   # add + bind
agentos agents bind --agent ops --channel slack --team T012345 [--account NAME] [--json]
agentos agents bind --agent ops --channel telegram --peer-kind direct --peer 12345
agentos agents bindings [--agent ops] [--json]     # in the order they are tried
agentos agents list --bindings
agentos agents list --tree [--json]                # team members under their coordinator
agentos agents add research --role researcher      # seed a bundled role (never overwrites files)
agentos agents team create [--prefix P] [--coordinator ID] [--roles roles.toml] [--workspace-root DIR] [--non-interactive] [--json]
# an agent with no --workspace lives beside the main workspace: <workspace_dir>-<id>
# (team members too, unless --workspace-root DIR puts them in DIR/<id>)
agentos agents unbind --agent ops --channel slack --team T012345   # exact match
agentos agents unbind --index 2 [--agent ops --channel slack ...]  # one rule by #
agentos agents unbind --agent ops --all
agentos config set session_access.visibility tree   # agents' session tools: all|agent|tree|self
agentos config set session_access.max_exchange_hops 4       # depth of one sessions_send exchange (default 8)
agentos config set session_access.max_exchange_messages 16  # sessions_send calls in one exchange (default 32)
agentos config set session_access.control none     # who may steer/stop another session's turn: tree (default)|pairs|none
agentos config set session_access.control_pairs '[["coordinator","researcher"]]'   # with control = pairs
agentos cron list
agentos cron add --every 1h --text "Summarize important updates" --name hourly-summary
agentos cron status <job-id>
agentos cron run <job-id> -y --json     # start a run now (returns once it has started); may post into a live session; without -y it asks on a terminal, and exits 2 when stdin is not one
agentos cron remove <job-id> -y --json
agentos cron runs <job-id>
agentos cron output <job-id>
```

`agents add --role` takes `coordinator`, `researcher`, `writer` or `reviewer` and
writes that role's `AGENTS.md`, `SOUL.md` and `IDENTITY.md` into the workspace
unless the files exist (those are reported as kept); an unknown role exits 2 and
lists the valid ones. `agents team create` adds a coordinator, researcher,
writer and reviewer in one config write, all ids checked first, with their
workspaces; the coordinator gets `allow_agents = [the three specialists]`,
`delegation_mode = "prefer"` and `max_concurrent_children = 3` (with `--roles`,
the number of other roles), the specialists `allow_agents = []`. That limit is
bounded by the gateway's child-run cap (`task_runtime.max_nested_concurrency +
max_concurrency - subagents.subagent_reserved_slots`, 6 by default); the command
prints the value, says when the cap bounds it, and writes none when the default
lane already allows the whole team. `--json` returns it as `specialistsAtOnce`,
with `concurrencyNote` set when the cap bounds it. A taken id
exits 2 and changes nothing; a failed write removes the workspaces it created.
`--prefix P` makes the ids `P-coordinator`, `P-researcher`, ... (a prefix of at
most 40 characters, each id at most 64); `--coordinator` names the coordinator; without `--non-interactive` (or `--json`) it asks first.
`--roles FILE` creates your own roles instead of the preset: a TOML file of
`[[roles]]` tables (`id`, `name`, `description`, `persona`, `instructions`,
`skills`, `model`, `avatar`; 2 to 12 roles) and an optional top-level
`coordinator` (a role id; `--coordinator` wins; default the first role). The
coordinator may hand work to every other role. The file is checked as the
`team.create` change from chat is (safe ids, 8 KB per persona or instructions,
no credentials, installed skills only); anything wrong exits 2 and writes
nothing. Read: [`agents.md#custom-roles`](agents.md#custom-roles)
Agent entries record `created_via` (`operator`, or `template` for `--role` and
the preset) and `created_by`. `agents add`, `delete`, `bind`, `unbind` and
`team create` exit 2 when run from inside an agent's own session; `list` and
`bindings` do not. `agents add` records `created_via = "operator"` unless
`--role` is given. `team create` prints (and `--json` returns under `kept`) the
role files it left alone in a workspace that already had them. `list --tree`
ignores `--bindings`, and `--json` wins over `--tree`. `agents delete` also
removes the agent from every other agent's `subagents.allow_agents` (a list it
empties stays `[]`: delegate to no one) and prints whose; `--json` returns them
as `removedFromAllowAgents`. `add`, `delete`, `bind`, `unbind` and
`team create` exit 2 and write nothing when the config file changed while they
ran (another command or the gateway wrote it): run the command again. They
take a lock on `<config>.lock` (mode `0600`) for the write and wait up to 30s
for another command holding it, then exit 2 the same way; a lock file left by a
command that crashed blocks nothing. `agents delete` asks to confirm before it
reads the config.

`agents bind` match flags: `--channel` (entry type, required), `--account`
(entry name; omit for every entry of the type), `--peer-kind group|direct`
with `--peer ID`, `--guild` (Discord), `--team` (Slack). The most specific
matching rule wins (peer, peer kind, guild, team, account, channel), then the
first in config; unmatched messages go to the channel entry's `agent_id`.
`bind` refuses a match another rule already has, and refuses an agent no
`[[agents]]` entry defines unless `--force`; it warns (exit 0) when the agent
is disabled or forced. A binding to an unknown or disabled agent falls back
to the channel entry's `agent_id`, not to the next matching rule. Slack `--team` / `--peer` are stored
upper-case. `unbind --index N` removes rule `#N` only (the `--agent` and match
flags given with it must be that rule's); `unbind --all` takes `--agent` and
no match flag. In `--bind`, everything after `group=` / `direct=` is the peer
id, `:` included. Routing changes need a gateway restart.
RPC: `agents.bindings.list|add|remove` (owner only; `add` takes `force`,
`remove` takes `index`). Read:
[`agents.md#routing`](agents.md#routing)

### Setup proposals (`setup.proposals.*`)

An agent asks for agent, team and routing changes by filing a proposal with the
`propose_setup` tool; see [`agents.md`](agents.md#set-up-agents-from-chat). You
decide it with these RPCs. There is no CLI command for them yet.

| RPC | Params | Result |
|---|---|---|
| `setup.proposals.list` | `status?` (`pending`, `approved`, `denied`, `expired`, `failed`, `applied`), `limit?` (1-200, default 50) | `{proposals: [...]}`, newest first |
| `setup.proposals.get` | `id` | `{proposal}`: `operations`, `changes` (`path`, `before`, `after`), `risks`, `requiresConsole`, `affected`, `requester`, `contentHash`, `expiresAt`, `decidedBy`, `result` |
| `setup.proposals.approve` | `id`, `contentHash` (the value `get` returned) | `{proposal, restartRequired}`; `proposal.result` has `applied`, `restartReasons`, `warnings` |
| `setup.proposals.deny` | `id`, `reason?` | `{proposal}` |
| `operator.unlock.mint` | none | `{nonce, expiresInMs}`: a single-use console unlock nonce (120 s); owner only. What `agentos console --unlock` calls |
| `operator.unlock.redeem` | `nonce` | `{proof, operator}`: spends the nonce, treats the calling connection as you (the gateway owner), returns the tab's session proof; refused on a connection recognized as an agent's (`operator.operator_required`; an unbound one is not recognized, so the nonce's secrecy is the protection) or for a spent or expired nonce (`operator.unlock_invalid`) |
| `operator.session.revoke` | `proof` | `{revoked}`: ends a session proof (the console's **Forget** on its own browser) |
| `operator.session.revoke_all` | none | `{revoked}`: ends every session proof and unspent nonce; owner only (refused for any agent binding, unbound included). What `agentos console --lock-all` calls |
| `operator.session.list` | `proof?` (marks the caller's own browser `current`) | `{sessions: [{id, label, createdAt, lastUsedAt, expiresAt, current}], lifetimeDays}`: the remembered browsers, never a proof; owner only (refused for every agent binding, unbound included) |
| `operator.session.forget` | `id` | `{forgotten}`: ends one remembered browser by the id the list shows; owner only |
| `devices.pair.mint` | `label?`, `password` (the vault password; not needed from the desktop app that spawned the gateway, nor in a request a paired device signed) | `{code, expiresInMs}`: a single-use pairing code. A vault not open yet is opened first: from its stored password in `auto` mode, else with `password`; one the owner locked stays locked (`devices.vault_locked`). Owner on the gateway's own machine (the desktop app's spawn secret, or the operator file or a console proof on a connection from that machine with no proxy in between), or a paired device that signs the request (see `devices.challenge`); refused to the gateway token alone from another machine and to every agent binding. What `agentos devices pair` calls |
| `devices.pair.request` | `pubkey`, `label?` | Enrollment surface only. Queues the uncompressed P-256 public key (base64) for five minutes. Returns `{requestId, deviceId, label, expiresInMs}`. |
| `devices.pair.list` | none | Host owner only. Returns `{requests}` with the same fields as above. |
| `devices.pair.approve` | `requestId`, `password?` | Host owner only. Same vault checks as local `devices.pair.mint`. Returns `{code, expiresInMs}` for the requested key alone. |
| `devices.pair.reject` | `requestId` | Host owner only. Returns `{rejected}`. Either decision consumes the request. Missing and expired IDs give `devices.request_unknown`. |
| `devices.enroll.complete` | `code`, `pubkey` (65-byte uncompressed P-256, base64), `keyFormat?` (`p256-raw`), `label?` | `{deviceId, label, gatewayId, epoch}`: spends the code and pairs the key. The label is the one the code was minted with; `label` here is used only when that was empty. A key that cannot be paired is refused once the code has matched and before it is spent: `devices.already_paired`, `devices.key_revoked`, `devices.key_format` (not a point on P-256), `devices.full`, `devices.vault_locked`; `devices.not_saved` when the file could not be written. Also on the `enroll` surface. What `agentos devices enroll` calls |
| `devices.list` | none | `{devices: [{deviceId, label, keyFormat (`p256-raw` \| `webauthn`), createdAt, lastUsedAt, current, synced}], epoch, state}`; `synced` is true for a passkey its platform syncs to other devices, null for a key that is not a passkey; owner only |
| `devices.revoke` | `deviceId` | `{revoked, epoch}`: ends the device, its sessions, its open connections and its unspent challenges; owner on the gateway's own machine (as for `devices.pair.mint`) or a device unpairing itself on a signed connection. `devices.revoke_not_persisted`: cut off in this process, but the file could not be written and the device returns at the next restart |
| `devices.challenge` | `method` | `{nonce, expiresAt, gatewayId, deviceId, method, statementVersion}` (plus `credentialId`, `rpId` for a browser's passkey; `statementVersion` is `2`, the statement with `secretsHash`, and a gateway without it predates that): a single-use nonce (120 s) for one signed request to `method`. Paired devices only. A signed request replaces the params with `{signed: {params, statement, signature, secrets?, secretsSalt}}`: `params` is the JSON text of the real params, `statement` the JSON text of `{gatewayId, deviceId, method, paramsHash, secretsHash, nonce, expiresAt}` (`paramsHash` = SHA-256 hex of `params`), `signature` the device key's P-256 signature (base64url `r\|\|s`) over `agentos/device-request/v1\0` + `statement`, and `secrets` carries passwords and keys, which are never in `params`. `secretsHash` = SHA-256 hex of `agentos/device-request-secrets/v1\0` + the 32 bytes of `secretsSalt` (base64url, drawn at random per request, never stored; one byte repeated is refused) + the `secrets` block (count, then each name in sorted order with its string or list of strings, every count and UTF-8 length a 4-byte big-endian prefix), over an empty block when there are none; a statement without it is refused with `device.signature_invalid`. A browser's passkey sends a WebAuthn assertion instead: `signature` (DER) with `authenticatorData` and `clientDataJSON` (base64url), over the challenge SHA-256(`agentos/device-request/v1\0` + `statement`), user-verified, from the gateway's own origin. From a device, `devices.pair.mint`, `trading.orders.approve`, `trading.dca.approve\|resume\|update`, `trading.trigger.approve\|resume`, `trading.bracket.approve\|resume`, `wallet.export`, `wallet.exportBatch` and `work.change.approve` are refused unsigned with `device.signature_required`; from a browser session the signed class is wider (every trading and wallet write, `config.set\|patch\|apply`, `env.*`, `secrets.*`, agents, skills, cron, MCP, channels, `sessions.patch`, `exec.approval.resolve`, `chat.unlock`, `work.change.approve\|revise`); each accepted signed request is recorded in the ledger |
| `chat.unlock` | `sessionKey`, `mode`, `idleMinutes`, `maxHours` | `{sessionKey, applies, unlocked, mode, idleExpiresAt, expiresAt, idleMinutes, maxHours, available, now}` (times in ms; `now` is the gateway's clock, so count down from `expiresAt - now`, never against the browser's own clock): from a paired browser's passkey session, signed (`device.signature_required` unsigned), unlocks that chat for that browser's sign-in, so the turns it starts there run at the owner's `[permissions] mode` (`mode`) instead of Ask until `[auth.devices] unlock_idle_minutes` with no turn from it or `unlock_max_hours` (see [remote access](remote-access.md#chats-from-a-browser)). `mode`, `idleMinutes` and `maxHours` are the terms the console showed, as `chat.unlock.status` gave them: when they are not what the gateway would grant now, `chat.unlock_terms_changed` and nothing changes; a missing one is refused. `unlocked: false, available: false` when `unlock_idle_minutes` is 0. `available: false` with `unlocked: true` is valid: no new unlock is offered, the live one still runs. From any other connection: `applies: false`, nothing changes. Sends `chat.unlock.changed` (the same object) to that browser session's connections. `exec.approval.resolve` takes `unlock: true` with `unlockMode`, `unlockIdleMinutes`, `unlockMaxHours` in a browser's signed answer to unlock the prompt's chat too, under the same rule (on a mismatch the prompt is not answered either; an unlock never grants more than the signed `unlockMode` nor lasts longer than the signed `unlockIdleMinutes` and `unlockMaxHours`, even if the owner raised them while the answer was taken); ignored unsigned, when denying, for a prompt raised in a subagent's or harness's session, and for a plugin's prompt. The result carries `unlock` only when it unlocked |
| `chat.lock` | `sessionKey` | the same object, `unlocked: false`: locks that chat for that browser's sign-in now; its next tool call asks again. Unsigned. `applies: false` from any other connection |
| `chat.unlock.status` | `sessionKey` | the same object: whether that chat is unlocked for this browser's sign-in, and until when. `applies: false` from any other connection |
| `devices.session.create` | none | `{session, expiresAt, header}`: a bearer session for the device whose key signed this connection, sent as `x-agentos-device-session` on HTTP requests |
| `devices.token.rotate` | `deviceId` | Host owner only. Ends the device's connections and sessions and returns `{deviceId, epoch, device_token}`. Transfer the replacement privately. See [changing a device token](remote-access.md#changing-a-device-token). |
| `devices.token.revoke` | `deviceId` | Host owner only. Returns `{deviceId, epoch}` and suspends the credential until rotation. |
| `devices.session.revoke` | `deviceId?` | Run `agentos devices revoke-sessions DEVICE_ID` on the gateway host, or `agentos devices revoke-sessions` on the paired machine itself. `{deviceId, ended}`: ends every HTTP session of one paired device and leaves it paired; `ended` is how many sessions ended, `0` included. The owner on the gateway's own machine (as for `devices.pair.mint`, no password) names any paired device with `deviceId`. A paired device ends only its own, on a connection its key signed (`devices.proof_required` otherwise); it may omit `deviceId`, and any other device's id is refused with `devices.operator_required`. Refused to a browser session and to every agent binding. `devices.unknown` for a device that is not paired. A browser socket that came in on one of the ended sessions is closed, and the chats it unlocked lock again |
| `operator.session.remember` | `label?` | `{proof, rememberedDays}`: mints a remembered proof for a console unlocked with the pasted secret; owner only |
| `setup.proposals.revert` | `id` of an applied proposal | `{proposal, restartRequired}`: undoes it now by applying the inverse change, recorded as a proposal with `kind: "revert"` and `revertOf`; the original gets `revertedBy`. Refused with `setup.revert_conflict` (and `details.conflicts`, the paths) when the config changed since, `setup.not_revertable` (not applied, or itself an undo), `setup.already_reverted`. Owner only |
| `setup.approvers.list` | none | `{codeChannels: [{channel, approvers}]}`: the channel entries that approve with a one-time code and who each may be given one (the console's code card; owner only) |
| `setup.proposals.code` | `id`, `channel` (an email entry with `setup_approvers`), `approver?` (required when the entry lists several; with one it defaults to that approver) | `{code, command, expiresAt, attempts, channel, approver, proposalId}`: a one-time code for `/approve-setup` on a channel without buttons; it is shown once, is bound to that approver, and a new call voids the old code |

`approve`, `deny` and `code` need proof that the connection is you: a connection that presents the
desktop app's secret or the gateway's owner secret (`operator.secret`). A connection an agent holds
is refused with `setup.operator_required`, and so is an unbound connection, since
it proves nothing. Read-only calls are refused on an agent's connection the same
way, and accepted from an unbound one.

**The web console proves itself, in one of two ways.** The loopback console is
unbound until the gateway accepts it as you:

- **A single-use unlock link.** `agentos console --unlock` (your own terminal on the
  gateway's machine; it exits 1 inside an agent's session, whether an
  `AGENTOS_*` session variable is set or a gateway process is among its
  ancestors, and for a remote gateway) connects with the `operator.secret` file like every
  owner-only command and calls `operator.unlock.mint`. The gateway returns a random
  nonce, keeps only its digest, and the link carries just `#unlock=<nonce>`: never
  the file secret. The nonce lives 120 seconds, works once, and only on a
  connection the gateway does not recognize as an agent's. The console redeems it
  with `operator.unlock.redeem` on its own WebSocket; the gateway treats that
  connection as you and returns a **session proof**, a second random value it
  minted (only its digest is kept, in the gateway database with a label, created and
  last-used times: it survives a restart, expires 30 days after its last use
  (`[setup] console_remember_days`, sliding, and never later than 90 days after it was minted), and is revocable with
  `operator.session.revoke` / `forget` or `--lock-all`). The browser keeps the proof in
  `localStorage` and presents it as `auth.operatorProof` every time it connects, so it
  is unlocked once, not once per gateway start. A replayed, expired or
  made-up nonce is refused (`operator.unlock_invalid`), as is an agent's connection
  (`operator.operator_required`, and the nonce stays valid for you).
  `--unlock` only prints the link (it never opens a browser, and `--unlock --open` is
  refused), so the nonce travels only through the terminal output you copy and the
  browser's address bar. The history entry is dead once the nonce is spent or
  expired; an unbound agent process that could read your terminal or the address bar
  within the ~2-minute window could race it, and `agentos console --lock-all`
  revokes every session proof.
- **The gateway's owner secret.** Pasting `<state>/wallets/operator.secret` (mode 0600,
  new at every gateway boot) into the console's **Unlock this browser** dialog puts it in
  the WebSocket `connect` as `auth.operatorSecret`. The secret is never in a URL; the
  console trades it for a remembered proof (`operator.session.remember`) and drops it.

The console sends either only to the gateway it is served from: a loopback or
`wss` URL with the page's own host and port, never a user-configured remote or
cleartext address. No HTTP endpoint serves the secret or a proof, and an HTTP
request that presents one is not treated as you. The same rules as for the CLI apply:
a connection opened while an agent shell is running is the agent's
(`via: "window"`) whatever it presents, and an agent token outranks both. The
hello (`hello-ok.auth.operator`) says where the connection stands:
`{proved, via, presented}`, where `via` is `unbound`, `window`, `token` or
`process` when `proved` is false and `presented` says whether a secret or proof was
sent (so the console can tell "unlock it" from "that one is old"). It never holds a
secret or a proof. A proof is as strong as the file secret and no stronger: a
same-user process that can read the browser's `localStorage` can use it (so can a detached
process of your user that is not a descendant of an agent's exec), until the
browser is forgotten (**Forget**, `--lock-all`) or has gone unused for the remembered
period. That is the cost of unlocking once; forget the browser on an account you do
not trust.

`config.set`, `config.patch`, `config.apply` and the `agents.create|update|delete`
and `agents.bindings.add|remove` RPCs refuse a write to `agents`, `agents_defaults`,
`bindings`, `session_access` and a channel's `agent_id` and `setup_approvers` from any
connection that carries an agent binding, **an unbound one included**: those
settings change through a setup proposal or your own connection.
`agents.files.set` (an agent's `AGENTS.md`, `SOUL.md`, ... prompt files) is refused to
any agent binding for another agent's files, an unbound console included; an agent
may still write its own. A console that proved it is you,
the desktop app and the CLI are not refused. Behaviour change: an unproved
loopback console could write these before; it now reads them and shows
"Unlock this browser to edit agents". Other settings (providers, channels' other
fields, budgets) are unchanged for it.

Refusals carry `details.reason`: `setup.hash_mismatch`, `setup.already_decided`,
`setup.expired` (30 minutes after filing; a claim at or after the expiry instant
is refused), `setup.stale_revision` (the config changed since filing, or while the
proposal was being applied; the proposal becomes `failed` and the agent proposes
again), `setup.doctor_error`, `setup.apply_failed` (the write failed and nothing
changed; a gateway that stopped mid-apply marks the proposal `failed` with
`result.error.code` `interrupted` at its next start, and the config may need a
look),
`setup.invalid_operation`, `setup.invalid_summary` (also when the summary holds a
credential), `setup.invalid_reason` (a deny reason that holds a credential),
`setup.too_many_pending`. `setup.console_required`: the proposal has
`requiresConsole: true` (below) and a chat channel, or a connection that is not the
console, tried to decide it. `setup.proposals.code` adds `setup.no_approvers` (the
channel is not an email entry with `setup_approvers`; `details.channels` lists
those that are), `setup.approver_required` (several approvers, none named;
`details.approvers` lists them) and `setup.code_limit` (three codes per proposal).

`requiresConsole` is set when the proposal is filed, from its typed operations and the
config (not from the agent's words), and is part of the content hash. It is `true`
when an operation widens `session_access`, or when the requesting agent is the target
of `agent.set`, `binding.add`/`binding.remove` or `agent.persona.set`, or is named in
an `allow_agents` list being set: an agent changing its own access, routing or persona.
It is also `true` for any `agent.persona.set` on an agent that existed before the
proposal, with or without `overwrite`, since `AGENTS.md` and `SOUL.md` are its system
prompt even when written for the first time. Chat channels show such a
proposal without buttons and refuse presses and codes for it; the console decides it. Not a refusal but a proposal result: `interrupted` in
`result.error.code` (see below).

A decision can also come from a chat channel (see
[`channels.md`](channels.md#approve-setup-proposals-from-chat)): the channel worker
checks that the sender is a `setup_approvers` entry of that channel, admitted by it,
and in a direct message, then calls the same approve path. `decidedBy` then reads
`{kind: "operator", connId: "channel:<name>:<user id>", surface: "channel" |
"channel_code", channel, senderId}`.

Events: `setup.proposal.created` and `setup.proposal.decided`, each `{proposal}`
with the same shape as `get`. They go only to your own (owner) connections: Control
connections with no agent binding. A Control connection that proves no owner
secret (`unbound`) does not receive them, because it cannot decide a proposal
either; a console that is not unlocked lists proposals by polling
`setup.proposals.list` instead. The console and the desktop app show each proposal
as a card (`docs/web-ui.md#setup-requests`, `docs/desktop-app.md#setup-requests`).

`--job-kind` picks what fires: `reminder` (delivers `--text` verbatim, no LLM),
`script` (runs a file, no LLM), `agent_turn` (the agent runs `--text` as a
prompt), or `system_event`. It defaults to `auto`, which is `reminder` for normal
targets — so the example above repeats that sentence hourly rather than
summarizing anything. Add `--job-kind agent_turn` to have the agent do the work.

### Running a script on a schedule, without a model

```sh
agentos cron add --every 5m --script watch-memory.sh --name memory-watchdog
agentos cron update <job-id> --script watch-disk.sh --workdir /srv/app
agentos cron add --every 15m --script watch_rss.py --name hn \
  --script-arg --url --script-arg https://news.ycombinator.com/rss
```

`--script` implies `--job-kind script` and resolves relative to
`~/.agentos/scripts/`; absolute paths, `~`, and `..` are refused, and so is a
symlink out of that directory. Subdirectories are allowed, and `{job_id}`
anywhere in the path is replaced with the created job's own id, so a job can own
a directory named after itself in one `add`. `.sh`/`.bash` run under bash,
anything else under python. `--workdir` sets the script's working directory; a
relative value resolves against the script's own directory, which is also the
default. `--script-arg` (repeatable) passes argv straight to
the script — never through a shell. Non-empty stdout is delivered verbatim, empty stdout is a silent
run, and a non-zero exit or `--timeout` delivers the error and fails the job.
Secrets are masked in the output, and the gateway token is withheld from the
child process. A script job runs under the agent's rules: the scheduler hands
it an agent token, so an `agentos trade` command inside it is an agent order
(threshold, daily cap, approval) and the owner-only commands fail in it.
The bundled `cron-watchers` skill ships scripts for RSS, JSON
endpoints, GitHub repos, and a number crossing a threshold that already follow
this contract.

#### Seeing what the script did

A job scheduled from the CLI has no conversation attached, so "delivered
verbatim" has nowhere to deliver to: the stdout lands on the run record and the
chat stays empty. `--session-key` names the chat the job reports into — the run
itself stays isolated, only the output is mirrored there:

```sh
agentos sessions list                       # copy the key of the chat you want
agentos cron add --every 5m --script watch-memory.sh --name memory-watchdog \
  --session-key 'agent:main:webchat:<id>'
```

Either way `agentos cron runs <job-id>` shows each run's `Output` and
`Delivery` columns. The `Output` column is a 500-character preview, so the whole
list stays small no matter how much a job prints; `agentos cron output <job-id>`
prints one run's output in full (the most recent run, or `--run <run-id>` for an
older one — run ids come from `agentos cron runs --json`). A `Delivery` of
`fwd:no_session_target` is the scheduler saying the script printed something
that reached no conversation — add `--session-key`. Jobs created from the Web UI
or from a chat already carry their originating session, so their output shows up
in that chat without any extra flag.

`agentos cron run <job-id>` (and Run now in the apps) returns as soon as the
run has started (`"status": "accepted", "started": true` with `jobId` and
`startedAt`); the run keeps going on the gateway even if the CLI or app
disconnects. Its exit code only says whether the run started: a missing job
exits 2, a busy, disabled or blocked one exits 1. The run's outcome shows up
in `agentos cron runs <job-id>` and `agentos cron output <job-id>` once it
finishes.

Add `--script` to an `--job-kind agent_turn` job instead and it becomes a
pre-run collector: its stdout is handed to the agent as context, and a tick
where it prints nothing skips the turn entirely — no LLM call at all. See
[`scheduling.md`](scheduling.md).

No LLM runs, so no tokens are spent — but nothing reviews the script before it
executes either. It runs on this host as you, unattended, so treat
`~/.agentos/scripts/` as trusted as your shell profile. Only an interactive CLI
or Web caller can create one; the in-agent `cron` tool refuses `job_kind='script'`
from a channel.

### Announcing to a specific channel

`--announce --channel telegram --to <chat-id>` pins where a job reports, and
`--account`, `--no-deliver`, `--best-effort-deliver`, and `--webhook-url` cover the rest.
The in-agent `cron` tool accepts the channel case too, through a `delivery`
object — also restricted to an interactive CLI or Web caller, so a chat
participant cannot redirect a job into a room they were never in. Webhook
delivery and failure destinations stay CLI/Web/RPC-only. See
[`scheduling.md`](scheduling.md#naming-a-channel-recipient).

### Letting a cron job run shell-based skills

A cron job of kind `agent_turn` runs at a
[permission mode](approvals-and-permissions.md#permission-modes) of its own:

```sh
agentos cron add --every 6h --agent main --mode auto \
  --name "LP check" --text "Use the senior-unilp-manager skill to review my LP positions"
agentos cron update <job-id> --mode ask
agentos cron list                       # the Elevated column shows the mode; empty = none
agentos cron update <job-id> --no-elevated
```

| `--mode` | The job's run |
| --- | --- |
| `ask` | Every file change and every command asks you first. |
| `auto` | Ordinary work runs; a command that cannot be undone or a secret file asks you. |
| `bypass` | Nothing asks except moving money. |

A new job you create yourself (console, CLI or RPC) without `--mode` runs at
your current `permissions.mode`, never above `auto`: `bypass` has to be asked
for by name. Nobody is at the keyboard when a job fires, so a job never asks:
what its mode would ask about is refused at once, in the job's turn and in
every subagent its run starts, and the agent takes another way or reports the
step as not done. Nothing waits in the approval queue. In the table below,
"asks you" means "is refused" for a job.

A job with no mode gets no shell (`exec_command`) and no file writes
(`write_file`, `edit_file`): a job stored before modes existed without
`--elevated`, one pinned with `--no-elevated` (stored as `elevated = "off"`),
or one created while the sandboxed posture is on.
`permissions.cron_default_mode` does not change that; see
[`configuration.md`](configuration.md#permissions).
A job the in-agent `cron` tool creates from a chat channel (or any turn other
than your own CLI/Web session) is stored with `elevated = "off"` and a `deny`
list of the tools its creator lacked; see
[`tools-and-sandbox.md`](tools-and-sandbox.md#delegated-work-and-caller-authority).

The older flags still work and cannot be combined with `--mode`: `--elevated`
and `--elevated-mode bypass` are `--mode auto`, `--elevated-mode full` is
`--mode bypass`. `cron list`'s Elevated column and the `elevated` /
`effectiveElevated` JSON fields keep those stored words (`on` = ask, `bypass` =
auto, `full` = bypass); `permissionMode` in `--json` rows is the mode's name.

Related flags: `--no-elevated` (no mode: no shell), and
`--tool-policy '<json>'` (`profile`, `allow`, `alsoAllow`, `deny` — can only
narrow the cron baseline). `profile` must be one of `coding`, `full`,
`memory_only`, `messaging`, `minimal`; omit the key to inherit rather than
inventing a name, since an unknown one is rejected when the job is written.
A mode is only accepted on agent-turn jobs; reminders and system events
never run an agent turn with the job's tool policy.

`--delegation` / `--no-delegation` (agent-turn jobs only, off by default) lets
the job's turn start subagents with `sessions_spawn` and wait for them inside
the run. A subagent never gets more tools or a higher mode than the job itself,
another agent must be named in the job agent's `subagents.allow_agents`, and
subagents still running at the job's `--timeout` are stopped. `cron list --json`
shows it as `delegation`. See [`scheduling.md`](scheduling.md#delegate-to-subagents).

`--acp <harness ids>` (agent-turn jobs only) grants the job ACP coding
harnesses: a comma-separated list such as `codex,claude`. The job's run may
start those, and only those, with `sessions_spawn(runtime="acp")`, in a managed
git worktree (`worktree=true`) or an `[acp] allowed_cwds` directory, gets the
answer inside the run, and stops them at its `--timeout`. `--acp-mode
{approve-all,approve-reads,deny-all}` fixes their permission mode (default
`approve-all`: edits and commands run with nobody asked, in that worktree or
directory; `approve-reads`: reads allowed, edits and commands rejected; `ask`
is refused because nobody answers a scheduled run) and needs `--acp`. On
`cron update`, `--acp <ids>` without `--acp-mode` keeps the mode the job
already has.
`--no-acp` removes the grant. `cron list` shows a `Harnesses` column when a job
has one, and `--json` rows carry `acp` (`null` without a grant). See
[`scheduling.md`](scheduling.md#let-a-job-drive-a-coding-harness).

`--dev` (agent-turn jobs only) is a dev job in one flag: `--elevated` (`--mode auto`),
`--delegation` and `--acp` for every coding harness installed on the gateway
(or the ones `--acp` names) with `approve-all`. A grant given or withheld beside
it (`--acp codex`, `--no-delegation`, `--no-elevated`) is kept as given. On
`cron update` it adds the three to the job's stored policy.

`cron add`, `cron update` and `cron status` print what an agent-turn job cannot
do with the grants it has (no shell, no subagents, no harness, or a harness
whose edits are rejected) and the flag that adds each, because such a job still
runs and reports success. `--json` carries the list as `missingGrants`. See
[`scheduling.md`](scheduling.md#a-dev-job-and-what-a-job-cannot-do).

`--delegation`, `--acp`, `--dev`, `--mode` (`--elevated` / `--elevated-mode`) and `--script` are the
gateway owner's: from an agent's shell (or any connection that proves no owner
secret) `cron add` and `cron update` fail with `cron.operator_required`, and so
does any `cron update` of a job that already has one of them, except pausing it
(`--disabled`), and any `cron update` that clears a job's explicit mode (a job
pinned to `--no-elevated`, sent `"elevated": null` or a `--tool-policy` without
`elevated`), since that check still counts such a job as running at
`cron_default_mode`. Other edits of plain jobs are unaffected.

In chat, the in-agent `cron` tool takes delegation and an `agent_id` (another
configured agent, the chat equivalent of `--agent`) from your own direct message
too, and a mode from there only as `auto`, when your direct message itself runs at
`auto` (`permissions.mode` is `auto` or `bypass`, or an older `owner_dm_mode =
"bypass"`); scripts stay console-only. Such a job is marked as created from your
direct message and capped again at every run; from your own terminal, an update
that raises a grant on it (`--mode` / `--elevated`, `--delegation`, or a `--tool-policy` that
raises its mode or turns delegation on) makes it a console job, and any other
update keeps the mark. An agent's connection never lifts it. See
[`scheduling.md`](scheduling.md#schedule-a-team-job-from-your-own-direct-message).

**What you are accepting.** Every time a job with a mode fires, with nobody
watching, an LLM decides which shell commands run on this host as you — no
sandbox, with your environment variables and API keys passed through to the
child process. In `auto` they run without a prompt unless they cannot be undone
or name a secret file; in `bypass` nothing asks except moving money. A bundled
skill command that signs with its hot-wallet key and moves funds is refused in
an unattended run (see
[Skill signing prompts](approvals-and-permissions.md#skill-signing-prompts)). `write_file`, `git_commit`,
`apply_patch` and `execute_code` stay off the offered tool surface, but
`exec_command` reaches all of them, so treat that list as a default rather than
containment. Most importantly, anything the job reads from the network
(`web_fetch`, `web_search`, RPC responses, token metadata) is untrusted input
one reasoning step away from that shell.

Still enforced: the never-bypassable command denylist; AgentOS's own protected
files (vault, owner secret, config), refused in every mode; the prompt before a
command that names `~/.ssh`, a real `.env` or another secret file, which `ask`
and `auto` keep and `bypass` drops; workspace lockdown and write-deny globs; no
private-memory reads (force-denied for every cron caller, and no tool policy can
revive them); no `cron` tool, so the job cannot schedule or elevate another; no
`sessions_spawn` unless you also passed `--delegation` or `--acp`; and
no `message` tool, so output goes only where you configured delivery. The
secret-file check is a text scan of the command, not containment: once
`exec_command` is on, treat secrets on disk as reachable.

A cron turn also never loads `USER.md`, so anything per-user the skill needs
(wallet address, chain, thresholds) has to come from the task text or the
environment.

Practical shape: one skill and one narrow task per job with a mode, a tight
`--timeout`, `--session-target isolated`, delivery and a failure destination
configured, and if the skill has a dry-run/confirm handshake, keep cron on the
read half and leave broadcasts to an interactive session.

### Overlapping runs, job health, and missed runs

```sh
agentos cron add --every 5m --job-kind agent_turn --text "Check the queue" --concurrency replace
agentos cron update <job-id> --concurrency forbid
agentos config set scheduler.startup_agent_delay_seconds 120
```

`--concurrency` (on `add` and `update`) says what happens when a run comes due
while the previous one is still going: `forbid` (default) skips it, `replace`
cancels the running run and starts the new one, `allow` runs both.
`agentos cron list --json` reports each job's `concurrency` and a `health`
block — `consecutive_failures`, `last_error` (the last finished run's error),
and `degraded` (true from 3 failures in a row).

After a laptop sleep each overdue job runs once, however many runs it missed.
After a gateway restart up to 5 missed jobs are caught up, staggered over 10
seconds; missed agent jobs wait `scheduler.startup_agent_delay_seconds`
(default `120`, `0` = no wait) so they do not compete with channel start-up.

Read:

- [`agents.md`](agents.md)
- [`scheduling.md`](scheduling.md)
- [`approvals-and-permissions.md`](approvals-and-permissions.md)

## Sandbox Posture Controls

```sh
agentos sandbox status
agentos sandbox status --json
agentos sandbox bypass
agentos sandbox full
agentos sandbox on
agentos sandbox reset
```

`agentos sandbox status` shows the current sandbox posture (`on`, `bypass`, `full`), whether runtime sandboxing and security grading are active, and a `Permission mode:` line (`ask`, `auto`, `bypass`, or `sandboxed`).

- `agentos sandbox on`: Restores the sandboxed posture (`sandbox = true`, `security_grading = true`, `permissions.default_mode = "off"`) and clears `permissions.mode`.
- `agentos sandbox bypass`: Runs on the host in Auto mode: disables runtime sandboxing and sets `permissions.mode = "auto"` (ordinary work runs; commands that cannot be undone and secret files ask).
- `agentos sandbox full`: Runs on the host in Bypass mode: disables runtime sandboxing and sets `permissions.mode = "bypass"` (nothing asks except moving money).
- To change only the mode, set it directly, for example `agentos config set permissions.mode ask` (`ask`, `auto` or `bypass`). See [Permission modes](approvals-and-permissions.md#permission-modes).
- Neither posture answers a skill signing prompt: a bundled skill command that signs with its hot-wallet key and moves funds always waits for you (see [Skill signing prompts](approvals-and-permissions.md#skill-signing-prompts)).
- `agentos sandbox reset`: Resets sandbox posture to AgentOS defaults (the same as `agentos sandbox bypass`: host execution, `mode = "auto"`).
- Your own direct message (a sender in a channel entry's `setup_approvers`) follows `permissions.mode`, never above `auto`. `agentos config set permissions.owner_dm_mode off` keeps it unattended like any other chat. See [Your own direct message](approvals-and-permissions.md#your-own-direct-message).

Pass `--config <path>` to target an explicit configuration file. Changes require a gateway restart (`agentos gateway restart`) to apply to running processes.

Read: [`tools-and-sandbox.md`](tools-and-sandbox.md)

## Cost, Diagnostics, and Replay

```sh
agentos context
agentos context --top 10 --json
agentos cost
agentos cost savings
agentos diagnostics status
agentos diagnostics on
agentos diagnostics off
agentos replay --session <session-key> --turn <turn-id>
agentos replay -s <session-key> -t <turn-id>
```

`agentos context` answers a different question from `agentos cost`: not what a
session spent, but what every request carries before the conversation starts.
Tool schemas dominate it — around 7,300 tokens on a stock install, charged on
every call in every turn — and the command prices each `[tools] profile` against
the current one so the trade is visible before you make it. A profile is fixed
for the session, so narrowing it does not disturb the prompt cache. `--top <n>`
(default 10) sets how many of the largest tools it lists. The figure already
leaves out deferred tools (`tools.defer_loading`, on by default): the long tail
the model loads on demand through `tool_search`, which the command counts on
its own line. `agentos config set tools.defer_loading false` sends every tool
on every request again. With `llm.provider = "codex_cli"` nothing is deferred
whatever the setting, and the command prices that.

Two turn-speed switches, both on by default. The first stops asking
api.openai.com and OpenRouter for parallel tool calls; the second keeps each
router tier's own thinking level instead of lowering it on cheap tiers (c0 at
most `low`, c1 at most `medium`):

```sh
agentos config set tools.parallel_calls false
agentos config set agentos_router.effort_by_tier false
```

The loop guard (on by default) tells the model when it keeps repeating a tool
call that returns the same result, then refuses the repeat, and ends the turn
with `loop_detected` if it tries again. To only log those decisions instead:

```sh
agentos config set tools.loop_guard observe
```

A reply that loops on the same line, paragraph or phrase is cut after its first
copy and continued once (`[llm.repetition_guard]`, on by default; see
[providers-and-models.md](providers-and-models.md#repetitive-output-guard)).
To let such replies run to the output limit instead:

```sh
agentos config set llm.repetition_guard.enabled false
```

Every CLI command logs to stderr at `INFO` and above, so its output is only
the command's own. Set `AGENTOS_LOG_LEVEL=debug` to see the debug-level events
too (the gateway process keeps its own configured `log_level`, `DEBUG` by
default, and `agentos chat` its `WARNING`).

`agentos cost` reports model usage and cost from the gateway. For each recorded
call it uses a positive provider charge when available and the pricing-table
estimate otherwise. The JSON breakdown keeps the original estimates in
`estimatedCostUsd` and the provider charges in `billedCostUsd`.
It reads the per-call usage history in `~/.agentos/state/usage.db`, so it
reports usage recorded since the upgrade that introduced that file,
one row per session and model (and tool or skill, when a call ran under one),
with `CreatedAt` the time of that row's last call. `--start-date` and
`--end-date` are inclusive UTC days in `YYYY-MM-DD`; a range or filter that
matches no recorded call prints an empty report. Only before the first call is
recorded does it show each session's lifetime totals instead (that fallback
cannot filter by date, tool or skill). A dim line under the table says which:
"Recorded per model call since <first call, UTC>" or "Lifetime session
totals"; `--json` carries the same as `source` (`records` or
`session_totals`) and `recordedSince` (epoch ms or `null`). At most 500
breakdown rows come back, most recent first; `--limit <n>` (1–5000) changes
the cap. When more rows match, `--json` carries `truncated: true`, the table
says so underneath, and CSV/export warn on stderr; the total still covers
every matching row. When a call in the date range could not be recorded, the
total reads "at least $…", a line under the table (on stderr for CSV) says that
the figures may be too low, and `--json` carries `missedCalls: true`, whichever
other filter is set. If `usage.db`
cannot be read the command fails (`usage.history_unavailable`) rather than
show lifetime totals; a corrupt `usage.db` is instead renamed to
`usage.db.corrupt-<UTC time>` and a new one started (see
[Usage per Day](usage-and-cost.md#usage-per-day)). From an agent's shell
(its agent token) it reports that agent's own usage only. While an agent's
shell command is running, the
gateway counts your own terminal's connection as that agent's and refuses the
report (`usage.operator_required`): run it again once the command ends.

```sh
agentos cost [--by-model] [--json] [--csv]
agentos cost --daily [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD] [--tz <zone>]
agentos cost --by-agent [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD] [--tz <zone>]
agentos cost --start-date YYYY-MM-DD --end-date YYYY-MM-DD
agentos cost --agent-id <agent-id> --channel-type <channel-type>
agentos cost --tool-name <tool-name> --skill <skill-name>
agentos cost --limit 100
agentos cost --export /path/to/export.csv
```

| Option | Purpose |
| --- | --- |
| `--by-model` | Group aggregate rows by model, also in `--json`, `--csv` and `--export`. |
| `--daily` | One row per day of the date range (below). |
| `--by-agent` | One row per agent for the date range (below). |
| `--tz` | With `--daily` or `--by-agent`: where a day starts, as an IANA name (`Europe/Berlin`) or a UTC offset (`+07:00`). Default: this machine's time zone. |
| `--json` | Emit machine-readable JSON. |
| `--csv` | Emit machine-readable CSV. |
| `--start-date` | Filter by start date (YYYY-MM-DD). |
| `--end-date` | Filter by end date (YYYY-MM-DD). |
| `--agent-id` | Filter by agent ID. |
| `--channel-type` | Filter by channel type. |
| `--tool-name` | Filter by tool name. |
| `--skill` | Filter by skill name. |
| `--limit` | Max breakdown rows, most recent first (default 500, max 5000); `truncated` says whether more matched. |
| `--export` | Path to export results (JSON/CSV). |

`--daily` and `--by-agent` print the sums of the `usage.daily` RPC, the ones the
Usage page shows. They differ from the other views:

- They cover a date range: the last 7 days ending today by default, at most 400
  days. With only `--end-date`, the 7 days up to it; with only `--start-date`,
  from it to today. The dates are days in `--tz`, not UTC days.
- The gateway sums every recorded call in the range, so no row limit applies
  and the total is complete. They take no agent, channel, tool or skill filter
  and no `--limit`; combining them is an error, as is using more than one of
  `--by-model`, `--daily` and `--by-agent`.
- A day before the first recorded call, or on which calls were made but none
  could be recorded, is shown as "not recorded", not as $0.
  In `--json` that day has `recorded: false` and `null` figures (empty cells in
  CSV), and `totals` is `null` when nothing in the range was recorded. A day
  after the first record without calls shows $0.
- A day with only some of its calls recorded is incomplete: its cost reads "at
  least $…", and so does the total of a range with lost calls, with a line that
  says why. In `--json`, `missedCalls: true` marks such a day, and at the top
  level the range; in the CSV of `--daily` the last column, `MissedCalls`, does.
  Which agent made the lost calls is not known, so `--by-agent --csv` prints
  that line on stderr instead.
- Usage with no agent id is listed as "Unattributed" (`agentId: ""`).
- Usage across all agents is yours: from an agent's shell they are refused
  (`usage.operator_required`), even with the agent's token.

### `agentos usage quota`

Shows the 5-hour and weekly subscription windows of Claude Code and Codex,
one row per harness, account and window. Each row has the share used
(`(stale)` once the window has reset since the reading), the reset time, how
old the reading is, and its source. The figures come from runs the gateway
made (the `rate_limit_event` in Claude Code's stream-json output, and the
`token_count` event in a Codex session file). Nothing is fetched online. The
last line says at what share scheduled runs wait for a reset (`[usage]
quota_defer_pct`). RPC: `usage.quota`, refused to agents
(`usage.operator_required`).

```sh
agentos usage quota [--json]
```

### `agentos cost savings`

`agentos cost` answers "what did I spend"; `agentos cost savings` answers "what
did the [Pilot Router](features/agentos-router.md) save me". It reads the local
decision log (`~/.agentos/logs/decisions-*.jsonl`) rather than the gateway, so
it works with the gateway stopped:

```sh
agentos cost savings                                  # summary + per-route table
agentos cost savings --json
agentos cost savings --csv
agentos cost savings --start-date 2026-08-01 --end-date 2026-08-31
agentos cost savings --pdf ~/pilot-router-savings.pdf
```

| Option | Purpose |
| --- | --- |
| `--pdf` | Write a branded, shareable PDF report to this path, in the Web UI's dark theme: the headline saving with a paid-vs-saved donut and mix bar, a stacked paid/saved bar per day, savings by routed model, and the per-route table. |
| `--json` | Emit machine-readable JSON. |
| `--csv` | Emit machine-readable CSV, one row per route pair. |
| `--start-date` | Filter by start date (YYYY-MM-DD, UTC, inclusive). |
| `--end-date` | Filter by end date (YYYY-MM-DD, UTC, inclusive). |
| `--log-dir` | Read a decision-log directory other than `~/.agentos/logs`. |

**Read the number correctly.** The baseline is *the most expensive model
configured in `[router.tiers]`* — what every routed turn would have cost had it
gone to your top tier — and not the model the request arrived with. Only input
tokens are priced, at list rates, so the dollar `saved` figure is an estimate
of the input-side difference, not a full-turn saving. Input read from the
prompt cache is counted at the full input price, so the real difference can be
smaller. Treat it as an
estimate at list prices, not a real bill: `actual` is the whole turn
(input + output), `top tier = actual + saved`, and the percentage is `saved`
over that estimated top-tier total, not a percentage of anything you were
charged — so phrase it as "routing saved an estimated…", never "I saved…".
The report covers routing alone: tool-result projection, short-reply
enforcement, prompt-cache savings and thinking mode are excluded, even though
the decision log carries them too. The `Requested` column names the
model the turn asked for, which is *not* the price comparison — a turn can be
routed back onto the requested model and still show a saving, because the top
tier is dearer than both.

Turns are logged only when the decision log is being written, so the window
starts at your oldest retained `decisions-*.jsonl` file.

Use diagnostics and replay when you need to understand why a turn behaved a
certain way. For Prometheus metrics (`/metrics`), OTLP trace export, and log retention
settings under `[observability]`, see [`configuration.md`](configuration.md#observability).

`agentos replay` prints one recorded turn from the decision log as a
transcript. It is read-only: no tools are re-executed.

| Option | Purpose |
| --- | --- |
| `--session` / `-s` | Session key (required). |
| `--turn` / `-t` | Turn ID (required). |

Read:

- [`usage-and-cost.md`](usage-and-cost.md)
- [`diagnostics-and-replay.md`](diagnostics-and-replay.md)
- [`configuration.md`](configuration.md)

## Doctor, models, migrate, reset

```sh
agentos doctor                         # --deep is the default
agentos doctor --quick --json
agentos doctor --agent main --gateway ws://localhost:18791/ws
agentos doctor --config ./agentos.toml # inspected when the local gateway is unavailable
agentos doctor --token "$AGENTOS_TOKEN" # default: AGENTOS_GATEWAY_TOKEN, then auth.token
agentos models list
agentos models list --provider openrouter --capability tools --json
agentos migrate                        # dry-run; auto-detects ~/.openclaw and ~/.hermes
agentos migrate --source hermes --preset full --apply --migrate-secrets
agentos migrate hermes --source <dir> --profile <name> --preset user-data
agentos migrate openclaw --skill-conflict rename --overwrite --json
agentos reset --key <session-key>
```

`agentos doctor` exits 1 when the install is not ready. It presents the
gateway token from `--token`, `AGENTOS_GATEWAY_TOKEN` or `auth.token` in the
config. Its `gateway` findings cover network exposure: a non-loopback bind
without auth, wildcard `control_ui.allowed_origins`, CORS `*` with
credentials off loopback, `trusted-proxy` mode without `auth.trusted_proxy`,
failed-auth rate limiting off, loopback exempt from the lockout behind a
same-host proxy, a token shorter than 24 characters, and
`auth.devices.mode = "required"` while `permissions.owner_dm_mode` is not
`off` (your own direct message is not held to a paired device). When no gateway
answers (one that refuses to start, or admits nobody) they are read from the
config file instead. Their fix commands write that file (`config set` with
`--config <file>`); see
[`remote-access.md`](remote-access.md). `--deep` (the
default) includes deeper memory diagnostics for `--agent` (default `main`);
`--quick` runs the shallow checks only. `--gateway` (or
`AGENTOS_GATEWAY_URL`) picks the gateway to ask, and `--config` names the
config to inspect when the local gateway is unavailable. `agentos models
list` talks to the running gateway and can filter by `--provider` and
`--capability`/`-c`.

`agentos migrate` with no subcommand scans `~/.openclaw` and `~/.hermes`;
there `--source` takes the source ids (`openclaw`, `hermes`, comma-separated)
and is required when both are found and stdin is not a TTY.
`agentos migrate openclaw` and `agentos migrate hermes` take a source
directory as `--source` instead. Every form is a dry-run report until
`--apply`:

| Option | Purpose |
| --- | --- |
| `--apply` | Apply the migration; without it only a dry-run report is produced. |
| `--preset user-data\|full` | Migration preset (default `full`). |
| `--profile <name>` | `hermes` only: Hermes profile name under `~/.hermes/profiles`. |
| `--migrate-secrets` | Copy recognized secrets (off by default). |
| `--overwrite` | Overwrite target workspace files after item-level backups. |
| `--include` / `--exclude` | Comma-separated migration option ids to include or exclude. |
| `--skill-conflict skip\|overwrite\|rename` | What to do when a skill already exists (default `skip`). |
| `--persona-conflict` | `openclaw` and auto-detect only: resolve SOUL/USER/AGENTS conflicts with `prompt` (default), `use-agentos`, `use-openclaw`, `merge`, or `skip`. |
| `--config` | AgentOS config path to write or preview. |
| `--json` | Emit machine-readable JSON. |

`agentos reset --key <session-key>` rotates the session to a fresh
transcript through the gateway (`--gateway`, default
`http://localhost:18791`). It exits 1 when the gateway refuses the reset,
and the session is then preserved.

## MCP Client Servers

`agentos mcp` edits the `[[mcp.servers]]` entries in the config file; no
gateway is needed. `probe` and `doctor --probe` open a one-off connection from
the CLI process itself (a stdio server is spawned as a child of your shell),
list the server's tools, and close it.

```sh
agentos mcp list [--json]
agentos mcp status [--json]
agentos mcp add fs --command npx --arg -y --arg @modelcontextprotocol/server-filesystem \
  --arg /srv/data --cwd /srv --env LOG_LEVEL=warn --include 'read_*,list_*' --exclude write_file
agentos mcp add docs --url https://mcp.example.com/mcp [--transport sse] [--header K=V] [--oauth]
agentos mcp disable fs
agentos mcp enable fs
agentos mcp probe fs [--timeout 20] [--json]
agentos mcp doctor fs [--probe] [--json]
agentos mcp remove fs
```

| Command | Notes |
|---|---|
| `list` / `status` | Config-only view; `status` adds counts. `--json` rows carry `envKeys`/`headerKeys` (names only, never values). |
| `add <name>` | Exactly one of `--command` (stdio; with `--arg` repeatable, `--cwd`, `--env K=V` repeatable) or `--url` (`--transport sse\|streamable_http`, default `streamable_http`; `--header K=V`, `--oauth`). `--include`/`--exclude` take globs, repeatable or comma-separated. Also `--tool-timeout`, `--connect-timeout`, `--disabled`, `--replace` (overwrite in place). The first server added switches `mcp.enabled` on; an explicit `mcp.enabled = false` next to existing servers is kept. |
| `remove <name>` | Delete the entry and its saved OAuth sign-in. |
| `enable` / `disable <name>` | Edit one entry; a disabled server is kept but never connected. |
| `probe <name>` | Connect, list tools, mark which the tool filter registers, close. Exit 1 when unreachable. |
| `doctor <name> [--probe]` | Validate the definition (command on PATH, `cwd` exists, URL shape, misplaced fields), then optionally probe and flag filter patterns that match no tool. Exit 1 on any error. |

Every write validates the whole config, backs the file up, and rewrites it
(comments are not preserved). `mcp` is owner-only: with a gateway running
the change is held until `agentos config reload`, then applies on restart.
Errors with `--json` go to stderr as `{"error":{"code":…}}` — `INVALID_ARGUMENT`
(exit 2), `NOT_FOUND` / `ALREADY_EXISTS` (exit 1). Guide: [`mcp.md`](mcp.md).

Settings without an `add` flag are edited in the file: per-server
`defer_loading` (`"auto"` | `true` | `false`: keep the server's tool schemas
behind `tool_search`), and under `[mcp]` `defer_tool_threshold` (8),
`defer_total_tool_threshold` (20) and `instructions_max_chars` (2000; server
text quoted in the system prompt, `0` = none).

## MCP Server Bridge

```sh
agentos mcp-server run
agentos mcp-server run --gateway ws://localhost:18792/ws
```

Read: [`mcp-server.md`](mcp-server.md)

## Install Inventory

`agentos dist` emits `workspace-state.json` — a reproducible, versioned
inventory of the install for support, release QA, or environment
comparison:

```sh
agentos dist
agentos dist --output workspace-state.json
```

With no flags the payload prints to stdout. `--output` (`-o`) writes it to
the given file instead (creating parent directories) and prints the
resolved path. The payload (`schema_version`, `agentos_version`,
`python_requires`, `bundled_channels`, `bundled_tools`,
`gateway_defaults`) is derived only from installed package metadata plus
hard-coded constants — byte-identical per install, with no environment
values, paths, or secrets.

Read: [`operations.md`](operations.md#install-inventory)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)

### Installed plugins

When connected as the operator, `agentos doctor` and the `plugins.list`
RPC list installed distributions advertising the `agentos.plugins` entry
point group. For example, an entry point `demo = "demo:register"` needs
a packaged `demo/agentos.plugin.toml` containing `name = "demo"`.
Names start with a lowercase ASCII letter and allow lowercase ASCII letters,
digits, underscores and hyphens up to 64 characters. Duplicate names are
marked `duplicate`. Missing, unreadable, oversized (over 64 KiB) or
mismatched manifests are marked `invalid`. The `discovered` status means
the metadata matched. Discovery never imports or activates plugin code.

### Enabling a plugin

An installed plugin is only listed until you name it in `[plugins] enabled`
and restart the gateway:

```sh
agentos config set plugins.enabled '["demo"]'   # replaces the whole list
```

**Trust model.** Enabling a plugin imports its package into the gateway
process. Its code runs with the gateway's authority, outside the sandbox and
the approval gates: it can read your config, credentials and wallets. Enable
only plugins whose code you trust as much as AgentOS itself. `plugins` is an
owner-only setting, so an agent's connection cannot change it and an edit of
the config file is held until you run `agentos config reload` (see
[Raw Config Editing](configuration.md#editing-the-file-while-the-gateway-runs)).

**Entry point contract.** At boot, after every built-in and MCP tool is
registered, the gateway calls each enabled plugin's entry point once with a
registrar. To expose a tool, use `register_tool`.

```python
# demo/__init__.py, advertised as  demo = "demo:register"  in agentos.plugins
async def hello(name: str = "you") -> str:
    return f"hi {name}"

def register(api):
    api.register_tool(
        "hello",
        "Say hello.",
        hello,
        parameters={"name": {"type": "string"}},   # JSON Schema properties
        required=[],
    )
```

The entry point is a plain function. A handler is an async function that
takes the declared parameters as keyword arguments and returns text. Tool
names use lowercase letters, digits and underscores, and a plugin registers
at most 64 tools, only while its entry point runs.

**What a plugin tool may do.** The tool is registered as
`plugin_<plugin>_<tool>` (hyphens in the plugin name become underscores),
here `plugin_demo_hello`, so it can never take the name of a built-in tool.
It goes through the same tool policy, argument checks, hooks and run budgets
as every other tool: allow or deny it by that name in `[tools]` or an agent's
tool policy. A plugin cannot mark its tool read-only, parallel or
pre-approved, so `POST /api/v1/tools/invoke` refuses it unless
`[tools.invoke] allow` names it, and scheduled jobs do not get it by default.
Its output reaches the model quoted as untrusted content.

**Gateway methods.** A plugin can also register an async handler that takes
one JSON object and returns a JSON object.

```python
async def greet(params):
    return {"greeting": "Hello " + params.get("name", "there")}

def register(api):
    api.register_gateway_method("greet", greet, surface="control")
```

With the `demo` plugin enabled, call the Control RPC `plugins.call` with
`{"method":"demo.greet","params":{"name":"Ana"}}` to get
`{"result":{"greeting":"Hello Ana"}}`. Omit `params` to pass an empty object.
The local owner must use the desktop app that started the gateway or a
local operator file or console proof. Agents and paired devices cannot call
plugin methods. Only the `control` surface is supported. A plugin may
register up to 64 methods. Each name starts with a lowercase ASCII letter
and contains up to 64 lowercase ASCII letters, digits or underscores.
The plugin prefix keeps these methods separate from built-in RPCs.

**HTTP routes.** Add `api.register_http_route("/greet", greet, auth="operator")`
inside the same entry point to accept JSON at `POST /api/v1/plugins/demo/greet`.
The handler receives only the JSON object and returns a JSON object. The
returned path always includes the plugin name. Up to 64 literal paths are
allowed per plugin, each at most 128 characters. Start each slash-separated
segment with a lowercase ASCII letter, followed by lowercase ASCII letters,
digits, underscores or hyphens. Only the local desktop owner can call
[plugin endpoints](http-api.md#plugin-endpoints).

**Tool approvals.** Call `api.before_tool_call(check)` once during registration.
The sync or async function receives the tool name and a copy of the admitted
arguments. Return `None` to continue or request one interactive decision.

```python
def check(tool, args):
    if tool == "plugin_demo_hello":
        return {"require_approval": {
            "title": "Send greeting",
            "description": "Review this greeting before sending it.",
            "severity": "warning",
            "allowed_decisions": ["approve", "deny"],
            "timeout_ms": 300000,
        }}
```

Use a title of 1–80 characters and a description of 1–512 characters.
Severity accepts `info`, `warning` (default) or `critical`. Include both
decisions. The timeout is 1–600000 ms and defaults to five minutes.
Approve a prompt in the web or desktop console. In terminal chat or a
channel, including an owner DM, the call stops immediately and asks you to
retry in a console. The prompt has its own timeout and leaves the remaining
tool execution time intact. The batch deadline still applies.
A denied, expired, malformed or unattended request blocks the call.
A synchronous hook runs on the gateway event loop and blocks it until it
returns. Use an async hook for work that waits on I/O.
The hook cannot grant access blocked by tool policy. Keep secrets out
of prompts, as the plugin approval queue records their contents.

**Channels.** Use `api.register_channel("inbox", adapter)` with an async
`ManagedChannel` instance. The gateway starts and stops `plugin.demo.inbox`
alongside configured channels. It defaults to agent `main`. Configured
names are reserved. Plugin channels cannot mount webhooks. A plugin may
register up to 64 channels. Declare a `policy` of type `ChannelAccessPolicy`
or a synchronous `evaluate_access` function on each adapter. Restrict direct
messages to the intended senders. A default policy allows direct messages.
An adapter with an `on_connection_change` attribute (initially `None`) gets a
function there before `start()`. Call it on the gateway's event loop, without
arguments, when the connection drops or returns by itself, so that
`channel.status` is sent at once.

**Failures never stop the gateway.** A plugin that is not installed, has an
`invalid` or `duplicate` manifest, raises while it is imported or while it
registers, or asks for a tool name that is already registered, is skipped as
a whole. None of its registrations stay active. Calls run without that
plugin's approval check. Check the loaded hooks before relying on them. `plugins.list` and
`agentos doctor` show, for each plugin, `enabled`, `loaded`, the `tools`, `hooks`, `channels`, `routes` and `methods` it
registered and a short `error` (for example `import failed (ImportError)`);
the full error is in the gateway log. An enabled name with no installed
distribution is listed with the status `missing`. The listing describes the
running gateway, so a change of `plugins.enabled` shows after the restart.
A run without a gateway (for example `agentos chat --standalone`) reads the
config file itself and loads the plugins it enables.
