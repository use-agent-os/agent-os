# Configuration

AgentOS can be configured from the onboarding wizard, the Web UI setup
flow, CLI commands, environment variables, and TOML files. Use CLI commands for
routine setup and edit TOML only for advanced or scripted deployments.

## Config Load Order

AgentOS reads configuration in this order:

1. `AGENTOS_GATEWAY_CONFIG_PATH`
2. `./agentos.toml`
3. `~/.agentos/config.toml`
4. built-in defaults

Use `--config ./agentos.toml` when you want to write or inspect a
project-local config file.

Saving settings in the Web UI or desktop app, or with `agentos config set`,
keeps the keys your file already has and adds the ones you saved. Other
settings you never wrote are not added while they are at their default, apart
from a few AgentOS records itself (`version`, `config_path`, `state_dir`,
`workspace_dir`). A new file, and the terminal setup commands, write every
setting.

## Secret Handling

Prefer environment-variable references for secrets:

```sh
export OPENROUTER_API_KEY="sk-..."
agentos configure provider --provider openrouter --api-key-env OPENROUTER_API_KEY
```

Avoid committing raw API keys to TOML files, shell history, examples, or issue
reports.

## Environment Variables

Environment variables live in `~/.agentos/.env` and are managed with
[`agentos env`](cli.md#environment-variables) or the Environment screen in the
Web UI. They are where credentials belong — skills and external binaries read
them, and AgentOS masks them in every listing.

### Load order and the shadowing trap

`.env` files are read once at process start, in this order, and **an existing
environment variable is never overridden**:

1. `os.environ` — whatever the shell that started AgentOS exported
2. `$CWD/.env`, then `$CWD/.env.test`
3. `~/.agentos/.env`

The first rule is the one that surprises people. If your shell exported
`OPENAI_API_KEY`, then writing that variable through AgentOS updates the file
and the running process, but a restart goes back to the shell's value. `agentos
env list` reports the source of each value (`process env` / `project .env` /
`AgentOS .env`) and the Web UI warns on the row, so this is visible rather than
something to discover through a confusing hour. To make the file authoritative,
remove the export and restart.

Likewise, a `.env` in the directory the gateway was started from wins over
`~/.agentos/.env` -- except for the names below and the runtime-steering ones
(`PYTHON*`, `ECC_BACKEND_CLASS`, `ETH_HASH_BACKEND`, `ETH_ACCOUNT_KDF`,
`SSL_CERT_FILE`, `SSL_CERT_DIR`, `SSLKEYLOGFILE`, `REQUESTS_CA_BUNDLE`,
`CURL_CA_BUNDLE`, `PYTHON_KEYRING_BACKEND`) and the wallet's RPC endpoints
(`RPC_BASE_URL`, `RPC_ROBINHOOD_URL`), which a project `.env` cannot set:
that directory is often writable by an agent's shell, and the values would
land in the process that holds the wallet keys. AgentOS logs
`env.project_env_name_ignored` for each one it skips. Put them in
`~/.agentos/.env` or export them before starting AgentOS.

### What cannot be written through AgentOS

Names that steer subprocess execution or AgentOS runtime posture are refused by
every AgentOS surface — the Web UI, the CLI, the RPC, and the agent tool:

- Loader and interpreter: `LD_PRELOAD`, `LD_LIBRARY_PATH`, `DYLD_*`,
  `PYTHONPATH`, `PYTHONHOME`, `PYTHONSTARTUP`, `NODE_OPTIONS`, `NODE_PATH`
- Shell and implicitly-invoked commands: `PATH`, `SHELL`, `IFS`, `BASH_ENV`,
  `EDITOR`, `VISUAL`, `PAGER`, `BROWSER`, `GIT_SSH_COMMAND`, `GIT_EXEC_PATH`
- AgentOS posture and state location: `AGENTOS_SENSITIVE_PATHS_DISABLED`,
  `AGENTOS_SENSITIVE_PAYLOAD_DISABLED`, `AGENTOS_REDACT_SECRETS`,
  `AGENTOS_STRIP_PROVIDER_ENV`, `AGENTOS_SHELL_DENYLIST`, `AGENTOS_SAFE_BIN_*`,
  `AGENTOS_AGENT_PERMISSIONS`, `AGENTOS_TRUST_ENV`,
  `AGENTOS_GATEWAY_TOKEN`, `AGENTOS_GATEWAY_CONFIG_PATH`, `AGENTOS_STATE_DIR`, `AGENTOS_ROOT`, and the
  bind settings
- Outbound routing: `AGENTOS_LLM_PROXY`, `HTTP_PROXY`, `HTTPS_PROXY`,
  `ALL_PROXY`, `NO_PROXY` — **in any casing**, because the libraries that read
  these names lower-case them first, so `Http_Proxy` routes traffic exactly as
  `HTTP_PROXY` does. `AGENTOS_LLM_PROXY` is applied to every provider client,
  so a writable proxy name would let a surface hand each request — API key
  header included — to a machine of its choosing. `AGENTOS_TRUST_ENV`, which
  decides whether the ambient `*_PROXY` names are honoured at all, is refused
  for the same reason. Configure a proxy through `llm.proxy` in the config
  file, or export it in the shell that starts the gateway.

**An agent's own connection is held to an allowlist.** A connection the
gateway recognizes as an agent's (agent token, a process the gateway spawned,
an open exec window) may `env.set`, `env.unset` or `env.import` only a name
the catalog marks agent-settable: a credential-shaped name (`*_API_KEY`,
`*_TOKEN`, ...) that an installed skill's `requires.env` or a built-in tool
declares. Provider keys, names only your `.env` holds, `AGENTOS_*` names, the
wallet's own `RPC_BASE_URL` / `RPC_ROBINHOOD_URL`, the
skill hot-wallet keys (`UNIV4_LP_PRIVATE_KEY`, `POOLSFUN_PRIVATE_KEY`,
`GMGN_PRIVATE_KEY`, whatever a skill manifest declares about them), and the
runtime-steering names above are refused with `env.protected`; so is
`env.reveal` of any secret (or uncatalogued) name, and of a hot-wallet key
always. Your own connections -- the
console, the desktop app, the CLI outside an agent's session -- are not
affected, with one exception: the wallet's two RPC variables win over
`trading.rpc_urls`, so, like every `trading` setting, a console tab that was
never unlocked with `agentos console --unlock` cannot write them. The agent's
`env_set` tool still asks for your approval per write.

Tools AgentOS spawns inherit most of `os.environ`, and several AgentOS guards
are themselves read from it, so a surface that could write these names could
widen what the agent is allowed to do. The `AGENTOS_` prefix is not
blanket-blocked — ordinary credentials such as `AGENTOS_LLM_API_KEY` remain
writable.

### Credentials and child processes

`exec_command` and `background_process` pass most of the environment to the
command they run, so `gh`, `aws`, `docker` and the rest keep working as they do
in your own shell. Three groups are treated differently:

| Group | Reaches a child? | Why |
| --- | --- | --- |
| `AGENTOS_GATEWAY_TOKEN` and the guard switches above | never | The token authenticates to the control plane; the switches let a child reconfigure the next call. |
| AgentOS provider keys (LLM, search, image, audio, embeddings) | yes, unless you opt out | Bundled skills read them from `os.environ`. Set `AGENTOS_STRIP_PROVIDER_ENV=1` before starting AgentOS to withhold them. |
| Everything else | yes | Your own credentials, in your own shell. |

`execute_code` is the other way round: it forwards a small fixed allowlist and
nothing else. A skill that needs its own API key there declares it, and the
name is added for the session that loaded the skill:

```yaml
metadata:
  agentos:
    requires:
      env: [CAP_API_KEY]
```

The value is read from the environment at spawn time and never enters the
transcript. A skill installed from a hub cannot declare one of AgentOS's own
provider keys this way — that request is refused and logged.

Output from `exec_command`, `background_process` and `process(action=log)` is
scanned for credentials before it reaches the model. Vendor-shaped keys, auth
headers, JWTs, private keys and DSN passwords are masked. Set
`AGENTOS_REDACT_SECRETS=0` before starting AgentOS to turn this off; it is read
once at startup, so a command the agent runs cannot switch it off mid-session.

File content is scanned the same way: `read_file`, `read_spreadsheet`,
`grep_search` and `edit_file`'s closest-match hint mask credentials on their way
back to the model, using a `«redacted:sk-…»` sentinel that cannot be mistaken
for a usable key and written back over the real one. This layer stays on even
under `/elevated full`, where the sensitive-path denylist is lifted, so an
elevated read of a secrets file does not put the secrets verbatim into the
persisted transcript. Reading one through the shell (`cat ~/.aws/credentials`)
gets the same treatment.

How hard the pass looks depends on the file. Credentials recognisable from their
own text — vendor-prefixed keys, JWTs, PEM private keys — are masked in every
file, source code included. The name-driven pass (`NAME=value`, `"name": value`,
`Authorization:` headers, DSN and URL passwords) is the only one that catches a
shapeless secret such as `aws_secret_access_key`, and it runs everywhere
**except** source code, where `api_key=self._api_key` is an identifier and
`apiKey: NotRequired[str]` a type: masking those would hand back code that no
longer matches the file. Configuration data — `.env`, `~/.aws/credentials`,
`~/.kube/config`, `.netrc`, `.ini`, JSON and YAML — gets the full pass.
`grep_search` judges each matched line by the path it came from, so one search
can span both kinds of file.

`git_status`, `git_diff`, `git_log` and `git_commit` are scanned too, and always
with the full name-driven pass. `git_diff` hands back whatever the repository
happens to contain, a committed `.env` included, so the git arguments say
nothing useful about what kind of content is coming back. A credential on a
diff's `+`/`-` line — or on the `++`/`--` columns of the combined diff a
conflicted merge produces — is masked like any other, and with the same
non-reusable sentinel the file surfaces use, so a masked diff fed back through
`git apply` fails loudly instead of writing a dead-looking key.

### What the outbound guard refuses

`http_request`, `exec_command` and `execute_code` refuse to put credential
*material* on the network: a PEM private key, an `/etc/passwd`-shaped line, a
vendor-prefixed provider key (`sk-ant-…`, `ghp_…`, `AKIA…`), or a connection
string with an inline password. The shell check only applies to commands that
can actually reach the network.

An opaque API key in an `x-api-key` or `Authorization` header is **not**
refused — that is how authenticated APIs work, and it cannot be told apart from
exfiltration by looking at the bytes. What keeps it safe is the credential path
above, not a pattern match. `web_search` is stricter than the rest, because a
search provider has no business with any credential in a query.

Set `AGENTOS_SENSITIVE_PAYLOAD_DISABLED=1` before starting AgentOS to disable
the check entirely.

The gate applies on *write* only. Values you set in your shell or by editing
`~/.agentos/.env` by hand keep working exactly as before.

### Credentials that already exist elsewhere

Before telling you a variable is missing, AgentOS checks whether it is already
obtainable. Today that means the GitHub CLI: if `gh auth login` has been run,
`GITHUB_TOKEN` and `GH_TOKEN` are reported as available and can be imported
with one command or one click.

Two properties are deliberate. Checking never reads the credential — it runs
`gh auth status`, not `gh auth token` — so a listing that mentions a source has
not touched a secret. And importing only ever happens when you ask for it,
because a token you granted to another tool becoming available to an agent
should not be something that happens quietly.

An imported value is a copy. It stays as it was when imported and will not
follow the source's own rotation; re-import to refresh it.

### Skill settings are not secrets

A skill may also declare ordinary settings — a directory, a format, a default —
under `metadata.agentos.config` in its `SKILL.md`:

```yaml
metadata:
  agentos:
    config:
      - key: wiki.path
        description: Path to the knowledge base directory
        default: "~/wiki"
```

These live in the TOML config under `[skills.config]`, not in `.env`, because
there is nothing to hide and a visible, diffable setting is easier to share and
review:

```sh
agentos config set skills.config.wiki.path /srv/wiki --config ~/.agentos/config.toml
```

When the agent opens the skill, the values currently in effect are appended to
what it reads, so it does not have to ask or go looking.

## Skill Prompt Budget

Every eligible skill is listed for the agent in a block appended to the system
prompt. `[skills].max_skills_prompt_chars` caps how large that block may get:

```toml
[skills]
max_skills_prompt_chars = 28000
```

The budget degrades one step at a time, so overrunning it by one skill costs a
little description text rather than every description in the block:

| Step | `skills_render_mode` | What the agent sees |
| --- | --- | --- |
| Fits | `full` | Every skill, full description |
| Over | `full_truncated` | Every skill, descriptions shortened to the longest length that fits (floor 120 chars) |
| Over even at 120 | `compact` | Names only, plus a pointer to `skill_list` |
| Still over | `compact_truncated` | Fewer names |

The shortened length is the widest one that fits, not a fixed step, so the block
spends the budget you gave it rather than settling well under it. The agent is
told the descriptions are shortened and where to read the full text.

Only the last step drops skills, and it drops the lowest-precedence layer first
— `extra` (the directories you listed in `skills.extra_dirs`), then `bundled`,
and only then `managed`, `personal`, `project`, `workspace`. A drop is logged as
`skills_filter.budget_truncated` with the names, and the affected skills report
a `prompt_budget` reason on the Skills screen. Any step below `full` is logged
as `skills_filter.budget_degraded` and recorded per turn as
`skills_render_mode` in the decision log, because a block that quietly lost its
descriptions used to be indistinguishable from one with fewer skills in it.

The default of 24000 is sized so a default install lists every bundled skill
*with* its description and still has room for roughly 17 skills you add — past
that, descriptions start being shortened. If `skills_render_mode` is not `full`
and you have context to spare, raise the budget; the alternative is
`skills.filter_enabled`, which injects only the skills relevant to each message
and so needs far less room. Lower it only if you are running a model with a
small context window: the whole-request ceiling on a model below roughly 64k
tokens can be smaller than this budget, in which case the skills block alone
would not fit.

With `filter_enabled = false` the list is identical on every turn, so it is
injected as part of the cacheable system prompt. With filtering on it is re-picked
per message and is kept out of the cached prefix instead.

## Skill Install Policy

`[skills.install_policy]` runs a command you own against every hub
skill before it is installed or updated:

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Turn the policy on. Enabled with no usable `command`, every install is refused. |
| `command` | `""` | Absolute path to the executable. Not resolved through `PATH`. |
| `args` | `[]` | Arguments, e.g. `["openclaw-install-policy"]` for ClawScan. |
| `pass_env` | `["PATH"]` | The only environment variables the command inherits. |
| `timeout_seconds` | `300` | The install is blocked when the command runs longer. |
| `max_output_bytes` | `1048576` | The install is blocked when the command prints more. |

The request and response format, and what `--force` can and cannot override,
are in [Install Security](features/skills.md#install-security).

## Skill Read Ceiling

`[skills].max_skill_view_chars` caps one `skill_view` result:

```toml
[skills]
max_skill_view_chars = 10000
```

This is a different budget from the one above, because a tool result is not
cached the way the system prompt is: a large skill costs its tokens again on
every re-read. The shipped skills are small (median 2 400 characters, largest
21 600), so the ceiling only engages for skills installed from a hub or written
for another agent — 56 000 characters for one, 87 000 for another, which is
14 000 to 22 000 tokens in a single tool result.

Over the ceiling, `skill_view` returns the skill's opening sections plus an
index of the rest, and the agent reads on with
`skill_view(name, section="<title>")` or `skill_view(name, file_path="...")`.
Two cases are deliberately left whole: a body with no headings, because there
would be no way to ask for the rest, and a body only slightly over the ceiling,
where the index would cost more than it saves. Set `0` to switch it off.

```sh
agentos config get skills.max_skills_prompt_chars
agentos config set skills.max_skills_prompt_chars 32000
agentos gateway restart
```

### Pinning a section

Which sections survive the cut is otherwise decided by where they sit in the
file, so a rule written into a large skill's tail is invisible and nothing says
so. A skill can mark a section to be returned wherever it sits, by writing
`<!-- always -->` on the line directly above its heading:

```markdown
<!-- always -->
## Rules

Every file this job needs lives in its own directory.
```

It is an HTML comment, so it renders as nothing anywhere the file is read as
markdown, and it only counts as a marker when it is the nearest non-blank line
above the heading — a skill that documents the marker does not pin whatever
heading follows the explanation. Pinned sections come out of the same ceiling
rather than adding to it: together they may take at most half of it, the opening
gets what is left, and a section that does not fit is left in the index instead
of being cut in half. Reserve it for invariants; pinning reference material
spends the opening on it.

A pinned section is worth little if it only lasts the turn that read it, so the
transcript keeps a `skill_view` result up to this ceiling rather than the short
preview it keeps of ordinary tool output. Raising `max_skill_view_chars` raises
what is stored per view with it.

## First-Run Wizard

```sh
agentos onboard
```

Common options:

```sh
agentos onboard --if-needed
agentos onboard --minimal
agentos onboard --provider openrouter --api-key-env OPENROUTER_API_KEY
agentos onboard --provider openai --model gpt-5.4-mini --api-key-env OPENAI_API_KEY
agentos onboard --provider ollama --model llama3.1
agentos onboard status
```

The router mode defaults to `recommended`. Use `--router disabled` when you want
direct single-model routing.

## Reconfigure One Section

The `configure` command edits a selected section:

```sh
agentos configure provider --provider openrouter --api-key-env OPENROUTER_API_KEY
agentos configure router --router recommended
agentos configure router --router openrouter-mix
agentos configure router --router disabled
agentos configure search --search-provider brave --api-key-env BRAVE_SEARCH_API_KEY
agentos configure x-search --api-key-env XAI_API_KEY
agentos configure channels
agentos configure image --image-provider openai --primary openai/gpt-image-1 --api-key-env OPENAI_API_KEY
agentos configure memory --memory-provider local --onnx-dir ~/.agentos/models/embeddings/google-embeddinggemma-300m
```

Supported sections:

- `provider`
- `router`
- `channels`
- `search`
- `x-search`
- `image-generation`
- `memory-embedding`

## Configuration Decision Table

| Need | Preferred command |
| --- | --- |
| First setup | `agentos onboard` |
| CI or install scripts | `agentos onboard --if-needed` |
| Change provider | `agentos configure provider ...` |
| Enable or disable routing | `agentos configure router ...` |
| Configure web search | `agentos configure search ...` |
| Configure messaging platforms | `agentos configure channels` |
| Inspect current values | `agentos config get` |
| Persist an advanced key | `agentos config set <key> <value> --config <path>` |
| Delegate coding to Claude Code / Codex | `agentos acp doctor`, then `[acp]` (see below) |

## Provider Configuration

Inspect provider support:

```sh
agentos providers list
agentos providers configure openrouter
agentos providers status
```

Onboarding-verified providers include:

- OpenRouter
- Bankr LLM Gateway
- OpenCAP
- Surplus Intelligence
- OpenAI
- Anthropic
- Ollama
- DeepSeek
- Gemini
- DashScope / Qwen
- Moonshot AI
- Zhipu / Z.AI
- Baidu Qianfan
- Volcengine Ark
- Claude Code (`claude_cli`) and Codex CLI (`codex_cli`)

AgentOS also carries provider registry entries for additional
OpenAI-compatible or self-hosted backends. Use `agentos providers list` on
your install to see the current catalog.

Read: [`providers-and-models.md`](providers-and-models.md)

### Subscription CLI providers

`provider = "claude_cli"` or `"codex_cli"` runs turns on the Claude Code or
Codex CLI you are logged in to, instead of an API key
([what that means](providers-and-models.md#subscription-cli-providers)).
`[llm]` needs only the provider and a model; `api_key` and `base_url` are not
used:

```toml
[llm]
provider = "claude_cli"
model = "sonnet"
```

`[cli_providers.claude_cli]` and `[cli_providers.codex_cli]` tune how the CLI
is run. Every key is optional:

| Key | Default | Meaning |
|---|---|---|
| `command` | `""` | Binary to run. Empty: `claude` / `codex` found on the gateway's `PATH`. Set a full path when the gateway's `PATH` does not have it (a service manager's often does not). |
| `extra_args` | `[]` | Arguments appended to the command line AgentOS builds, for a flag it does not model. |
| `fresh_timeout_s` | `600` | Seconds without any output from the CLI, while no tool call is waiting, before the request fails as a timeout (and is retried or failed over): in a new CLI session. |
| `resume_timeout_s` | `600` | The same, in a resumed CLI session. |
| `tool_wait_timeout_s` | `1800` | Seconds the CLI process may wait on a tool call the engine never answers (a cancelled turn) before it is stopped. The CLI's own tool timeout is set above this, so an approval can take this long. |
| `allow_api_key_env` | `false` | Pass the vendor's API-key variables (`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`; `OPENAI_API_KEY`, `CODEX_API_KEY`, `OPENAI_BASE_URL`) through to the CLI. Off, they are removed so the CLI uses its subscription login. |
| `reseed_max_chars` | `12000` | Characters of earlier conversation given to a new CLI session when the previous one cannot be resumed (newest kept). `0` sends only the new message. |

```toml
[cli_providers.claude_cli]
command = "/opt/claude/bin/claude"

[cli_providers.codex_cli]
tool_wait_timeout_s = 3600
```

Environment form: `AGENTOS_CLI_PROVIDERS_CLAUDE_CLI__COMMAND`,
`AGENTOS_CLI_PROVIDERS_CODEX_CLI__TOOL_WAIT_TIMEOUT_S`, and so on. The
section is applied on a config commit, to runs started after it.

State: `<state>/provider_cli/sessions.json` records which CLI session
continues which AgentOS session (ids and hashes, no content, no credentials;
at most 2,000 entries, 30 days), and `<state>/provider_cli/workdir` is the
empty directory the CLIs run in.

### OpenCAP

See [Providers and Models — OpenCAP routing](providers-and-models.md#opencap-routing)
for the canonical setup, model catalog, routing, and pricing behavior.

### Surplus Intelligence

See [Providers and Models — Surplus Intelligence routing](providers-and-models.md#surplus-intelligence-routing)
for the canonical setup, model catalog, routing, and pricing behavior. Set
`AGENTOS_SURPLUS_LIVE_PRICING=0` to use static price estimates instead of its
live marketplace catalog.

### Ollama plain-text mode

AgentOS supports Ollama native tool calls. For a local model that does not
reliably implement Ollama's tool-call protocol, select the model separately,
then turn on plain-text mode.

Check which models are installed with `ollama list`, then configure the
provider and model:

```sh
agentos configure provider --provider ollama --model <your-local-model>
```

Then disable model-visible tools and the router in `agentos.toml`:

```toml
[tools]
enabled = false

[agentos_router]
enabled = false
```

For a remote or non-default host, set `base_url` under `[llm]` (e.g.
`http://10.0.0.42:11434`).

`tools.enabled = false` is a hard plain-text mode: no tool definitions are sent
to the provider and no tool handler is exposed for the turn. When you do enable
tools on smaller local models, keep a positive `agent_max_iterations` so
malformed or repetitive tool calls terminate predictably.

### Deferred tools

By default a request carries only the tools a typical turn needs. The long tail
— 30 builtins: audio generation, skill administration,
`x_search`, `http_request`, `subagents`, `sessions_cancel`, `propose_setup`, the Image Flows tools (`flow_list`,
`flow_run`, `flow_publish`, `flow_get`, `flow_create`, `flow_update`), and a few more — is left out; the system prompt
lists each by name with a one-line summary under "Tools that must be loaded
first", and so does the `tool_search` tool. The model calls `tool_search` to
load the ones a task needs, and they stay loaded for the rest of the session (a
reset starts lean again). On a stock gateway a request carries 41 tool schemas
instead of 70 (40 instead of 69 while `browser` is hidden: not installed,
disabled, or attach mode not confirmed). The spreadsheet/document builders and the git tools stay loaded:
with them one load away the model reached for the shell instead. Reading a skill with `skill_view` also loads the tools that skill
lists in `requires_tools`. Policy still applies: a tool the session may not use
is neither listed nor loadable. A surface narrowed by an allowlist (an agent's
`tools.allow` or `profile`, a cron job's tools) defers nothing. Neither does a
turn on `codex_cli`: that CLI reads the tool list once, at start, so a tool
loaded during the turn could not be called.

To send every tool on every request, as before:

```toml
[tools]
defer_loading = false
```

`agentos context` shows what a request carries with the current setting.

### Parallel tool calls

When a model has several tool calls that do not depend on each other, issuing
them in one response saves a full provider round trip per extra call; the
runtime already runs them concurrently. By default AgentOS asks for this with
`parallel_tool_calls: true` on the providers whose API is known to accept the
field (api.openai.com and OpenRouter); every other OpenAI-compatible endpoint
(OpenCAP, Bankr, Surplus, DeepSeek, Zhipu, Gemini-compatible, Ollama, local
servers) gets nothing, and Anthropic already allows parallel tool use unless
told otherwise. The system prompt's tool section carries the matching
instruction. To send nothing, as before:

```toml
[tools]
parallel_calls = false
```

### Loop guard

A model can get stuck calling the same tool with the same arguments and getting
the same answer back, or going back and forth between two calls. Each of those
calls succeeds, so nothing else stops the turn until its iteration budget runs
out. The loop guard watches every turn for that and acts in two steps:

1. **Warn.** Once a call has returned the same result three times, or two calls
   have alternated six times, a short `[Loop check]` note is appended to that
   tool result so the model reads it next to the output.
2. **Block.** A call that has already returned the same result four times (or
   that would stretch an alternation with no new results to eight calls) is not
   run: every call of that batch gets a result saying it was not run and why,
   and the model is asked to reassess. If the model proposes a repeat again in
   the same turn, the turn ends with the error code `loop_detected` and a
   message for the user.

Only repeats that produce nothing new count: a call whose result changed (a log
that grew, a file that was edited) starts over, and a successful file edit or
command resets the count of every other call. Status polls (`process` poll/log,
`*_status` tools, child-session status) get a much larger allowance before they
are refused. The guard starts from zero on each new message, so asking for the
same action again is never blocked by an earlier turn; the "same call failed
again" streak (`tool_failure_loop_block_threshold`) resets on a new message too.

To keep the old behaviour — decisions are only written to the turn call log:

```toml
[tools]
loop_guard = "observe"   # default "enforce"
```

### Provider retries

Rate limits, overloads and transport blips are retried on the same model,
bounded by a count and a wall-clock budget; a repeated timeout may compact the
context once. Top-level keys:

- `agent_max_provider_retries` (default `6`): same-model retries of one
  provider call.
- `agent_retry_budget_seconds` (default `90`): seconds those retries may spend,
  counting the waits and the failed attempts (each attempt at most 10 s) from
  the first failure. The first retry is always made unless its wait alone is
  longer than the budget. `0` leaves only the count.
- `agent_timeout_context_recovery` (default `true`): after a timed-out request
  was retried and timed out again, compact older context once and retry, when
  the request is large (at least half of what preflight compaction lets a
  request grow to); otherwise fail over to the next model, or fail.

```toml
agent_max_provider_retries = 6
agent_retry_budget_seconds = 90
agent_timeout_context_recovery = true
```

See [Providers and Models — Retrying transient failures](providers-and-models.md#retrying-transient-failures).

### Repetitive output guard

A response that degenerates into the same line, paragraph or phrase over and
over is cut after the first repeated copy, its provider stream is closed, and
it is continued once; a second loop ends the turn with `repetition_detected`.
On by default with conservative thresholds; see
[Providers and Models — Repetitive Output Guard](providers-and-models.md#repetitive-output-guard)
for how it decides. To turn it off:

```toml
[llm.repetition_guard]
enabled = false
```

## Prompt Cache Configuration

Controls prompt prefix caching for LLM providers that support it (Anthropic, OpenAI, DeepSeek, OpenRouter, etc.):

```toml
[prompt_cache]
mode = "auto"   # "auto" | "on" | "off"
```

- `auto` (default): Enables prompt caching when the active provider and model support prefix caching.
- `on`: Forces prompt caching on.
- `off`: Disables prompt caching.

Environment variable override:
```sh
export AGENTOS_CACHE_MODE="auto"   # auto | on | off
```

> [!NOTE]
> The legacy `prompt_cache.enabled` key and `AGENTOS_CACHE_ENABLED` environment variable are deprecated and mapped automatically to `mode` (`on`/`off`) with a deprecation warning.

## Router Configuration

Router modes:

| Mode | Use when |
| --- | --- |
| `recommended` | You want the selected provider's default routing profile. |
| `openrouter-mix` | You want OpenRouter mixed-model defaults. |
| `disabled` | You want one configured provider/model for every turn. |

Commands:

```sh
agentos configure router --router recommended
agentos configure router --router openrouter-mix
agentos configure router --router disabled
```

Router-supported provider profiles depend on the installed build and configured
provider. Read [`features/agentos-router.md`](features/agentos-router.md) before
using direct model runs for evaluation. For what the four text tiers
(`c0`–`c3`) mean and how a turn is assigned to one, see
[Model Tiers](features/agentos-router.md#model-tiers).

### Router strategy

Independent of the mode above, `agentos_router.strategy` picks how the router
classifies each turn:

| Strategy | Default | Behavior |
| --- | --- | --- |
| `pilot-v1` | Yes | English-optimized local ML router: an AgentOS-native, self-trained model (MiniLM embeddings + ONNX inference). Decides on-device with no LLM call and nothing leaves the machine. The bundle ships in the wheel under `src/agentos/agentos_router/models/pilot_v1/`; when it's missing (e.g. a source checkout without `git lfs pull`) the strategy tags the decision `pilot_unavailable` and routes the turn to the default tier (c1). Runtime deps are `numpy`/`onnxruntime`/`tokenizers` (in the `recommended` and `ml-router` extras); a minimal install without them degrades the same graceful way. Tunable via the `[agentos_router.pilot]` sub-table below. See [`features/agentos-router.md`](features/agentos-router.md#the-pilot-strategy) for status and upgrade notes. |
| `llm_judge` | No | Each turn is classified by a small LLM judge call instead of the local ML bundle. See "Local judge" below. |
| `jev` | No (experimental) | Each turn is classified by one call to typesafe.ai's Jev "System One" classifier. Sends the current turn text to typesafe.ai; returns a calibrated probability that feeds the confidence gate plus a `high_risk` score that floors destructive / production requests at c3. Requires `TYPESAFE_API_KEY`; a missing key, HTTP error or timeout degrades to the default tier with `jev_unavailable` telemetry. Tunable via the `[agentos_router.jev]` sub-table below. See [`features/agentos-router.md`](features/agentos-router.md#the-jev-strategy). |

```toml
[agentos_router]
strategy = "pilot-v1"   # default; or "llm_judge", or "jev" (experimental)
```

### Effort by tier

A turn the router sends to a cheap tier also runs with less reasoning: when the
thinking level is the router's own pick (the shipped tier table's level, or
the pilot controller's per-turn choice), `c0` turns run at most at `low` and `c1` turns at most at `medium`; `c2`, `c3`
and the image tier keep their configured level. A level is only ever lowered,
never raised, and the model choice does not change. It does not apply when
`[llm] thinking` is set, when an explicit model overrode the route, when the user pinned a route or a model with
router control, or when `[agentos_router.tiers.<tier>] thinking_level` is set to
something other than the shipped value. Config files store the whole tier table,
so a level equal to the shipped one cannot be told apart from a hand-written
one; use `effort_by_tier = false` to keep it. Only providers with a thinking-level concept are affected
(Anthropic effort, OpenAI reasoning effort, OpenRouter `reasoning.effort`).
Each lowered turn logs `turn_runner.effort_by_tier`. To keep the tier's level
on every turn:

```toml
[agentos_router]
effort_by_tier = false
```

Jev settings live in their own sub-table (all fields optional; defaults shown):

```toml
[agentos_router.jev]
# api_key = "..."                   # literal key; prefer the env var below
api_key_env = "TYPESAFE_API_KEY"    # env var consulted when api_key is unset
base_url = "https://api.typesafe.ai"
model = "jev-latest"
input_max_chars = 4000              # min 1000; the turn is head/tail truncated
high_risk_threshold = 0.7           # 0..1; high_risk >= this floors the turn at c3
# timeout_seconds = 8.0             # unset: derived from routing_timeout_seconds
short_circuit_enabled = true        # greetings/acks skip the API call
agentic_floor_enabled = false       # true: tool-bearing turns never go below c1
```

`api_key` is redacted on every public surface (`agentos config get`, the Web
UI, RPC) and is **never written to `config.toml` when it equals
`$TYPESAFE_API_KEY`** — the wizard stores the key in the env store and leaves
the config pointing at `api_key_env`.

Router runtime dependencies (`onnxruntime`, `numpy`, `tokenizers`) stay in the
`recommended` / `ml-router` extras rather than the core install: a minimal
install without them does not fail — the router degrades to the default tier
and emits `pilot_unavailable` telemetry.

The supported strategies are also selectable from the Mode dropdown in
onboarding (Web UI wizard and CLI), a four-option selector: **Local ML —
English-optimized (Pilot)** (`pilot-v1`, the default), **Smart routing
(LLM-based)** (`llm_judge`), **Jev cloud classifier (typesafe.ai,
experimental)** (`jev`), or **Off**. The legacy **Smart routing (on-device)**
(`v4_phase3`) option is no longer offered. The "Judge model" field only appears
for the LLM-based strategy; the "Pilot safety net" field only appears for the
Pilot strategy; the "TypeSafe API key" field only appears for the Jev strategy.

#### Provider-switch profiles

When onboarding switches to another LLM provider, AgentOS saves a profile for
the provider being left and restores it when you return. Profiles live under
`[provider_profiles]` in `config.toml`.

A profile holds only what belongs to that provider:

- the active model and the non-secret connection settings — `base_url`,
  `proxy`, `api_key_env`, `max_tokens`, `thinking`, and provider routing
  preferences;
- the provider's router slice — whether the router is enabled, its tier
  profile, any tiers you authored yourself, and the Smart Routing judge target
  (`judge_model`, `judge_provider`, `judge_base_url`).

Install-wide router settings are deliberately **not** part of a profile:
`strategy`, `default_tier`, `rollout_phase`, `auto_thinking`, the Pilot
thresholds and the judge short-circuit tuning all stay on `[agentos_router]`.
Retuning any of them while another provider is active is kept, not reverted by
the next switch.

Tier tables that AgentOS wrote itself — the shipped per-provider defaults, or
the pinned tiers of a local provider — are not stored in the profile. They are
re-derived when you switch back, so upgrading AgentOS still moves you onto the
current recommended models. Tiers you edited yourself are stored verbatim and
restored unchanged.

Passing an explicit model when you switch back always wins over the remembered
one, and a local provider's tiers are re-pinned to it.

Credentials are never copied into a profile: neither a literal `api_key` nor a
local `judge_api_key`. Returning to a provider you configured with a literal
key asks you to re-enter it. Use `api_key_env` for credentials you want to
survive a provider switch.

A profile is only saved for a provider you actually configured, and a profile
that no longer parses is dropped on load rather than blocking gateway startup.

#### Upgrading from v4_phase3

Historical onboarding persisted `strategy = "v4_phase3"` explicitly in
`~/.agentos/config.toml`. The default has since flipped to `pilot-v1`, so on the
next config load AgentOS **automatically migrates** any config still pinning
`v4_phase3`:

- the strategy is rewritten to `pilot-v1`;
- the original file is backed up verbatim next to it as
  `config.toml.backup.<timestamp>` (mode `0600`; like the config itself, a
  sensitive path an agent's shell and file tools cannot read);
- the flip is logged, and the rewrite is idempotent (a config already on
  `pilot-v1` is left untouched, with no backup).

There is no way to keep `v4_phase3` in config — the legacy engine and its
model bundle were removed from the tree (Phase C), onboarding no longer offers
it as a Mode option, and a value that bypasses the file migration (e.g. an env
override) normalizes to `pilot-v1` at config load.

#### Pilot strategy settings

When `strategy = "pilot-v1"`, the optional `[agentos_router.pilot]` sub-table
tunes the Pilot router:

```toml
[agentos_router]
strategy = "pilot-v1"

[agentos_router.pilot]
# Under-routing safety-net floor (0.0–1.0). The effective cutoff is
# max(safety_net_threshold, router.confidence_threshold), so a value below the
# confidence threshold has no effect. Default 0.5.
safety_net_threshold = 0.5

# Override the Pilot artifact directory. Defaults to the bundled
# `models/pilot_v1/` root; set this to point at a bundle elsewhere on disk.
# pilot_artifact_dir = "~/pilot_v1"
```

### Local judge (Ollama / LM Studio)

This section applies only when `agentos_router.strategy = "llm_judge"` — the
default `pilot-v1` local strategy makes no LLM call
and have no judge to configure.

With the `llm_judge` strategy, the router classifies each text turn with a
small LLM judge. Instead of a cloud model you can point the judge at a local
OpenAI-compatible endpoint (Ollama, LM Studio, llama.cpp, vLLM) — no cloud
credentials required, and zero bytes added to the package.

In the interactive router setup, pick **Local endpoint** for the judge model and
supply the base URL (for example `http://localhost:11434/v1`) and the model
name. Onboarding validates the URL shape and runs one test classification call
to verify the endpoint is reachable.

Equivalent config (`[agentos_router]` in `agentos.toml`):

```toml
[agentos_router]
strategy    = "llm_judge"
judge_model = "llama3"
judge_base_url = "http://localhost:11434/v1"
# judge_api_key is optional — local endpoints usually accept any token; a
# placeholder is used when unset. It is redacted in logs.
judge_api_key = ""
```

`judge_base_url` only takes effect when `judge_model` is set. When it is, the
judge client is built against that endpoint and the usual "judge provider must
match `llm.provider`" constraint is bypassed. The resolved judge is logged at
boot (`router.judge_resolved` with `source="local"` and the base URL) and
reported by `agentos doctor`.

## Search Configuration

Inspect search providers:

```sh
agentos search list
agentos search status
agentos search query "AgentOS release notes"
```

Configure search:

```sh
agentos configure search --search-provider duckduckgo
agentos configure search --search-provider brave --api-key-env BRAVE_SEARCH_API_KEY
agentos configure search --search-provider tavily --api-key-env TAVILY_API_KEY
```

Runtime-supported search providers in this build include Brave Search, DuckDuckGo,
and Tavily Search. Additional provider metadata may be present for future or
not-yet-runtime-supported integrations.

Read: [`search.md`](search.md)

## X (Twitter) Search Configuration

`x_search` is a separate tool, not a `web_search` backend: xAI runs the search
against X's post index and returns a synthesized answer with citations.

Credentials come from either a SuperGrok / X Premium+ login or an xAI API key,
and the login wins when both exist:

```sh
agentos auth login xai
agentos auth status
```

```sh
agentos onboard catalog x-search
agentos configure x-search --api-key-env XAI_API_KEY
agentos configure x-search --x-search-model grok-4.5
```

| Key | Default | Notes |
| --- | --- | --- |
| `x_search.enabled` | `true` | Off hides the tool even when a key is present. |
| `x_search.model` | `grok-4.5` | Any Grok model with server-side `x_search` access. |
| `x_search.base_url` | `https://api.x.ai/v1` | Must be HTTPS; a rejected value falls back to the default. |
| `x_search.api_key` | `""` | Pasted key. Persisted to config like other capability keys. |
| `x_search.api_key_env` | `XAI_API_KEY` | Read at call time, so no restart after changing the variable. |
| `x_search.reasoning_effort` | `""` | `low`, `medium`, `high`, `xhigh`, or empty for the model default. |
| `x_search.timeout_seconds` | `180.0` | One attempt. Range 30-300. |
| `x_search.total_timeout_seconds` | `300.0` | Whole call including retries. Range 30-600. |
| `x_search.retries` | `2` | 5xx, timeout, and connection errors only. Range 0-5. |

The tool is hidden from the model until a credential resolves, and its usage
bills xAI directly rather than appearing in `agentos cost`.

Read: [`x-search.md`](x-search.md)

## Browser automation

```toml
[browser]
enabled = true
headless = true
cdp_port = 0
attach_confirmed = false
allowed_domains = []
restrict_evaluate = false
```

| Key | Default | Notes |
| --- | --- | --- |
| `browser.enabled` | `true` | Off hides the tool even when the binary is installed. |
| `browser.headless` | `true` | Managed mode; `false` opens a visible window. |
| `browser.binary_path` | `""` | Optional explicit path to `agent-browser`; otherwise found on `PATH`, then in the usual npm global directories (nvm, fnm, Volta, pnpm, Bun, Homebrew, `~/.npm-global`). |
| `browser.cdp_port` | `0` | `0` = managed. `>0` = attach to your Chrome's debug port. Localhost only; a URL is never accepted. |
| `browser.attach_confirmed` | `false` | Must be `true` for attach mode to run — it can drive signed-in sessions. |
| `browser.tab_indicator` | `true` | Marks the tab the agent is working in (title prefix and a frame) in attach mode or with `headless = false`. |
| `browser.allowed_domains` | `[]` | `[]` = open web (SSRF still blocks private ranges). A non-empty list bounds navigation in AgentOS and in the engine. Entries are hostnames and cover subdomains — `["example.com"]` allows `example.com` and `www.example.com`, but not `evil-example.com`. A leading `.` or `*.`, a scheme, a port, userinfo and a path are accepted and reduced to the hostname, so `https://example.com/x` and `*.example.com` mean the same as `example.com`. An entry that cannot be reduced to a hostname is refused at config time, naming the accepted format. |
| `browser.persist_profile` | `false` | `true` keeps cookies/login between sessions (written to disk). |
| `browser.session_ttl_minutes` | `15` | Idle sessions are reaped after this. Range 1-1440. |
| `browser.max_sessions` | `3` | Concurrent browser sessions; oldest-idle evicted. Range 1-20. |
| `browser.snapshot_max_chars` | `24000` | A snapshot or `get_text` result over this is cut on a line break, with a note saying how to read the rest (narrow it with `selector`/`depth`, or read text with `get_text`). |
| `browser.dialog_policy` | `must_respond` | `must_respond`, `auto_dismiss`, or `auto_accept` for native dialogs. |
| `browser.dialog_timeout_s` | `300.0` | Watchdog for an unanswered dialog. Range 1-3600. |
| `browser.restrict_evaluate` | `false` | `true` blocks sensitive JS primitives in `eval` (off by default — it also blocks ordinary DOM extraction). |
| `browser.allow_unsafe_evaluate` | `false` | `true` overrides `restrict_evaluate` for a trusted page. |

The tool is hidden from the model until the `agent-browser` binary is installed.

Read: [`features/browser.md`](features/browser.md)

## Channel Configuration

List supported channel types:

```sh
agentos channels types --json
agentos channels describe slack
agentos channels add telegram --name personal
agentos channels status
```

Channel saves update configuration. Restart the gateway after edits:

```sh
agentos gateway restart
agentos channels status <name> --json
```

See [`channels.md`](channels.md) for details.

### Setup approvers

`setup_approvers` is a key of every `[[channels.channels]]` entry. It lists the
platform user ids that may approve or deny an agent's setup proposal from this
channel, in a direct message with the bot.

```toml
[[channels.channels]]
type = "discord"
name = "my-discord"
token = "..."
allowed_user_ids = ["123456789012345678"]
setup_approvers = ["123456789012345678"]
```

| Key | Default | Meaning |
| --- | --- | --- |
| `setup_approvers` | `[]` | Platform user ids (Telegram numeric id, Slack member id, Discord snowflake, email address). Empty turns channel approval off for the entry. A comma-separated string is accepted; blanks and duplicates are dropped, email addresses are lower-cased and Slack member ids upper-cased. An approver must also be an admitted sender of the channel. A group, channel or chat id is never sent a card. On Telegram, Slack and Discord a listed sender's direct message is also treated as yours (it follows `permissions.mode`; see [Permissions](#permissions)). |

An agent's connection cannot set or change it (same rule as a channel's `agent_id`);
your console, the desktop app and your own CLI can. `agentos doctor` reports an
approver that is not admitted, one that is not a user id, and the channel types
that cannot approve. See
[`channels.md`](channels.md#approve-setup-proposals-from-chat).

### Agent routing bindings

`[[bindings]]` sends part of a channel's inbound traffic to another agent
than the entry's `agent_id`. Manage them with `agentos agents bind` /
`unbind` / `bindings`, or edit the file:

```toml
[[bindings]]
agent_id = "ops"
comment = "Ops group"          # optional note
[bindings.match]
channel = "telegram"           # entry type, required
account = "personal"           # entry name; omit for every entry of the type
peer_kind = "group"            # group or direct
peer_id = "-1001234567890"     # group/channel id, or DM sender id; needs peer_kind
# guild_id = "..."             # Discord guild
# team_id = "T012345"          # Slack workspace
```

| Key | Default | Meaning |
| --- | --- | --- |
| `agent_id` | required | Agent that answers the matched messages. An unknown or disabled agent is a doctor warning, not a startup error; its messages go to the channel entry's `agent_id`. |
| `match.channel` | required | Channel entry `type`. |
| `match.account` | unset (any) | Channel entry `name`. |
| `match.peer_kind` | unset (any) | `group` or `direct`. |
| `match.peer_id` | unset (any) | Group/channel id or DM sender id; requires `peer_kind`. `"*"` means any. Upper-cased for `slack`. |
| `match.guild_id` | unset (any) | Discord guild id. |
| `match.team_id` | unset (any) | Slack team id. Upper-cased for `slack`. |
| `comment` | unset | Free-form note. |

The most specific matching rule wins (peer, peer kind, guild, team, account,
channel; inside the peer tier a rule for a Discord thread itself beats one for
its parent channel), then the earliest in the file; with no match the entry's
`agent_id` answers. Changes apply after a gateway restart. An agent's
connection cannot change `bindings`, nor a channel entry's `agent_id`. Read: [`agents.md#routing`](agents.md#routing)

## MCP Configuration

Use **Settings › MCP** in the Web UI for normal MCP setup. It supports
live connect/disconnect controls, inline validation, OAuth authorization, and a
Robinhood Trading preset under **Add server**.

For scripted deployments, configure servers in TOML:

```toml
[mcp]
enabled = true
connect_timeout_seconds = 10

[[mcp.servers]]
name = "robinhood-trading"
transport = "streamable_http"
url = "https://agent.robinhood.com/mcp/trading"
oauth = true
tool_timeout_seconds = 30

[[mcp.servers]]
name = "filesystem"
transport = "stdio"
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "/srv/data"]
cwd = "/srv"                     # stdio only; default: the gateway's own
enabled = true                   # false keeps the definition, never connects
connect_timeout_seconds = 20     # overrides mcp.connect_timeout_seconds
tool_filter.include = ["read_*", "list_*"]
tool_filter.exclude = ["read_secret"]
```

Per-server keys (all optional; an existing config keeps working unchanged):

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | A disabled server is skipped at boot and `mcp.connect` refuses it. |
| `cwd` | unset | Working directory for a `stdio` server (`~` expands). A missing directory is reported by name. |
| `connect_timeout_seconds` | unset | Per-server connect timeout; unset uses `mcp.connect_timeout_seconds`. |
| `tool_filter.include` | `[]` | `fnmatch` globs on the server's own tool names; empty registers every tool. |
| `tool_filter.exclude` | `[]` | Globs to skip; wins over `include`. Matching is case-sensitive. |
| `defer_loading` | `"auto"` | `true` keeps the server's tool schemas out of requests until `tool_search` loads them, `false` always sends them. `"auto"` defers when the server has more than `mcp.defer_tool_threshold` tools (default 8) or all MCP servers together have more than `mcp.defer_total_tool_threshold` (default 20). |

`mcp.instructions_max_chars` (default 2000, `0` = none) caps the server-written
`instructions` quoted in the system prompt's "Connected MCP Servers" section.
All enabled servers connect concurrently at boot, and calls to one stdio server
no longer queue behind each other; see [`mcp.md`](mcp.md#how-the-agent-sees-mcp-servers).

The filter runs before registration, so a filtered tool never reaches the model
or the tool registry. If a server cannot be reached at boot, or a `stdio`
server's process exits on its own, the gateway reconnects it in the background
after 30 s, doubling up to 10 min, logging once per failed attempt; a crashed
server's tools are unregistered until it is back. `mcp.status` reports the
pending retry. Manage entries from the terminal with `agentos mcp` — see
[`mcp.md`](mcp.md).

`mcp` is an owner-only setting: a stdio server is a command the gateway
itself runs, so an agent's connection cannot register or enable one through a
config RPC, a file edit of `[mcp]` is held until `agentos config reload`, and
`mcp.connect` / `mcp.disconnect` / `mcp.oauth.*` fail for an agent's connection
with `mcp.operator_required`. Settings › MCP in the console works as before.

Supported transports are `stdio`, `sse`, and `streamable_http`. The MCP SDK is
included in the standard AgentOS installation, so Streamable HTTP and OAuth work
without installing an additional package extra.

`stdio` servers are spoken to with the framing the MCP stdio transport defines:
one compact JSON-RPC message per line on the subprocess's stdin and stdout.
AgentOS neither sends nor expects the LSP-style `Content-Length` header, so the
reference `@modelcontextprotocol/server-*` servers work unmodified. Replies are
matched to their request id, so notifications a server interleaves with them are
skipped rather than mistaken for a result.

`sse` is the legacy HTTP+SSE transport from the 2024-11-05 spec revision; prefer
`streamable_http` for new servers. On `sse`, `url` is the endpoint AgentOS opens
the event stream against — the URI it POSTs JSON-RPC to is chosen by the server
and announced in the stream's `endpoint` event, so there is nothing to configure
for it. A relative endpoint resolves against `url`; one pointing at a different
scheme or host is refused and nothing is posted to it. If the server opens the
stream but never advertises an endpoint, the connection fails after
`tool_timeout_seconds`.

The HTTP transports accept `http://` and `https://` URLs only, and both connect
through the same SSRF guard the built-in HTTP tools use. `http://localhost:PORT`
and LAN-hosted servers keep working — the guard blocks cloud metadata endpoints
(`169.254.169.254` and friends), which serve instance credentials and are never
a valid MCP target. The check runs against the address the socket actually
dials, so a short-TTL DNS name cannot answer safely for the check and with the
metadata address for the connection.

### MCP tool names and results

Each tool a server exposes is registered for the agent as `mcp_<tool>`, so a
server's `search` tool is `mcp_search`. That short name is what tool
allowlists and denylists refer to.

When two servers expose a tool with the same name, the first one to connect
keeps the short name and the later one is registered as
`mcp_<server>_<tool>` instead of replacing it. Servers connect at startup in
the order they appear in `[[mcp.servers]]`, so the first configured server
wins. `<server>` is the server's `name` lowercased with every run of characters
outside `[a-z0-9_]` turned into `_` (`Linear-Prod.v2` becomes
`linear_prod_v2`); if two server names reduce to the same text, a `_2`, `_3`
suffix keeps them apart. The gateway logs `mcp.tool_name_collision` naming the
server that got the long name, and the `mcp.status` RPC lists each connected
server's `tools` plus a `toolMap` from registered name to the server's own tool
name. A server connected later (after OAuth, or from the MCP screen) takes
whichever names are free at that moment.

When a server marks a result as an error (`isError`), the call comes back to
the model as a failed tool result whose message quotes the server's error text
(capped). A call that exceeds `tool_timeout_seconds` fails the same way.

Output from an MCP tool is written by the server, not by AgentOS, so it is
handled like `web_fetch` output: wrapped in an `<untrusted source='mcp:<server>/<tool>'>`
envelope and counted against the external-content result budget.

OAuth access and refresh tokens are not written to `config.toml`. AgentOS keeps
them in a server-scoped JSON file under the configured state directory with
file mode `0600` inside a `0700` directory on POSIX systems. On Windows, the
credential file inherits the current user's state-directory ACL. Removing the
server, or giving it another name or URL, from the MCP screen also deletes that
credential file, and so does `agentos mcp remove`.

The file also records when the access token expires and the authorization
server's metadata found at sign-in (its token endpoint may be on another host),
and AgentOS refreshes the token with the saved refresh token before it
expires, so a short-lived token (some servers issue ten-minute ones) keeps
working without another sign-in. If the
server refuses the refresh, the call fails with a message that the server
needs to be signed in again, the saved tokens are dropped, and `mcp.status`
reports `authenticated: false`, so Settings › MCP offers sign-in. A transport
that drops after a failed request reconnects on the next tool call; until then
`mcp.status` reports the server as `connected: false`.

## Memory Configuration

Useful commands:

```sh
agentos memory status
agentos memory index
agentos memory list
agentos memory search "project preference"
agentos memory show <path>
```

Configure embedding behavior:

```sh
agentos configure memory-embedding
```

Memory can combine Markdown-backed sources with SQLite keyword and semantic
indexes. The exact memory shape depends on the configured provider and local
embedding support.

An external memory provider (`[memory.provider]`) is asked for recall before
every turn of a private conversation, a scheduled job or heartbeat that runs in
the main session included. Group and channel chats, jobs with a session of their
own, subagents and stateless prompts get none, as with `MEMORY.md`. Each agent
has a store of its own: one whose provider was not available when the gateway
started has no external memory until the next start (the log says
`memory.no_external_store`), and never uses another agent's.
`[memory] recall_timeout_seconds` (default `1.5`) is a hard
deadline on that recall: a slower recall does not hold the turn, which goes on
without it and logs `memory.recall_timeout`. The late recall is not cancelled;
it finishes in the background and its result stands in on the session's next
turn if that turn's recall is late too.

```toml
[memory]
recall_timeout_seconds = 1.5
```

Proactive recall (`[memory.recall]`) searches the built-in memory index for
the user's message before each interactive turn and adds strong matches as a
fenced `## Recalled Memory` block. Its quick trigger search shares
`recall_timeout_seconds`; the deep lane (a wider search plus one small-model
summary, run for questions about the past) has its own deadline. Heartbeat,
cron, sub-agent, inter-session, group and channel turns never run it.

```toml
[memory.recall]
enabled = true                 # proactive recall before each interactive turn
mode = "escalate"              # deep lane: escalate | always | off
trigger_min_score = 0.65       # 0-1; how strong a trigger hit must be to inject
trigger_max_hits = 3
max_injected_chars = 1800      # cap on the whole fenced block
deep_timeout_seconds = 8.0
deep_max_summary_chars = 400
deep_max_results = 6
provider = ""                  # deep-lane model; empty inherits the session's chat model
model = ""
```

Environment overrides follow the nested convention, e.g.
`AGENTOS_MEMORY_RECALL__MODE=off`. With `provider` and `model` empty, the deep
lane uses the model the session is chatting with this turn: the session's
pinned model, else the agent's model, else a router hold, else the primary
`[llm]` model. It uses the turn's own provider credentials and always runs
with thinking off. If you chat with a large or slow model, set `model` to a
fast one. The call is the auxiliary task `memory_recall`, so
`AGENTOS_MEMORY_RECALL_PROVIDER` / `AGENTOS_MEMORY_RECALL_MODEL` and
`[auxiliary.tasks.memory_recall]` override both. `[auxiliary]` applies only
when no chat provider is configured. See
[`features/memory.md`](features/memory.md#proactive-recall).

The memory review (`[memory.nudge]`) is a short background turn that saves
durable facts from the conversation: every `interval` user turns, and with
`before_compaction` once more right before a proactive or manual compaction
summarises a private chat. That review is bounded by `timeout_seconds`, can
only add (new entries, appended notes; no replace, remove or overwrite), and
is skipped when the compaction would summarise nothing
(`nothing_to_compact`, decided without a model call) and for compactions
forced by a full context; the compaction does not depend on what it saved.
`[memory.nudge]` and `[memory.recall]` changes apply without a restart.

```toml
[memory.nudge]
enabled = true
interval = 10                  # user turns between reviews; 0 disables (both triggers)
max_iterations = 6
timeout_seconds = 90.0         # also the most a manual compaction waits for its review
before_compaction = true       # review once before a proactive or manual compaction
```

### Learning review and skill curator

`[learning]` runs a background review that proposes memory and skill changes,
and a curator that archives skills nobody uses. It is separate from
`[memory.nudge]` above: the review is one auxiliary-model call (task
`learning_review`, so `AGENTOS_LEARNING_REVIEW_MODEL` /
`[auxiliary.tasks.learning_review]` point it at a cheap model) that reads a
bounded digest of the conversation, the saved memory and the skill list, and
answers with strict JSON. It has no tools and never blocks the reply. Its calls
show up under `aux:learning_review` in `agentos cost`.

```toml
[learning]
mode = "propose"                    # off | propose (drafts only) | auto (apply at once)
review_interval_turns = 10          # user turns between reviews; 0 disables this trigger
review_interval_tool_iterations = 15  # tool calls since the last review; 0 disables
max_digest_chars = 12000
max_proposals_per_review = 5
max_pending = 50                    # drafts kept; the oldest are dropped past this
timeout_seconds = 90.0
excluded_run_kinds = ["memory_nudge", "cron", "heartbeat", "subagent", "recall"]

[learning.curator]
enabled = true
stale_days = 30                     # unused this long: archived (a move, never a delete)
interval_hours = 24.0               # one pass a day, only while no turn is running
```

With `mode = "propose"` nothing is written to memory or skills until
`agentos skills learned apply <id>`. With `auto`, a proposal is applied at once
through the same checks the tools use (a skill the scanner merely warns about
stays a draft). Every applied change keeps its previous version, so
`agentos skills learned undo <id>` reverts it. Set `mode = "off"` to stop the
review (and its auxiliary-model cost); the curator has its own `enabled`. The
review only runs for private conversations, never for group chats, cron,
heartbeat or sub-agent sessions. The turn counters live in the process, so a
one-shot `agentos agent` run never reaches the interval; the review is meant
for the gateway and interactive sessions. See
[`features/skills.md`](features/skills.md#learned-skills-and-the-curator).

### Turn setup concurrency

Before a turn's first model request AgentOS reads several independent things:
the memory-provider recall, proactive memory recall, live trading context, the deferred tools
the session has loaded, the recent transcript for the router, and on the first
turn of a session the memory index warm-up. `[task_runtime]
concurrent_turn_setup` (default `true`) runs them concurrently and applies the
results in the same order as before, so the prompt is byte-identical either
way. Set it to `false` to go back to running them one after another.

```toml
[task_runtime]
concurrent_turn_setup = true
```

### Stopping a turn

A turn that is streaming or between steps when it is stopped is asked to stop
first: the model's stream is closed, no further request is sent and the turn
ends on its own. `[task_runtime] turn_cancel_grace_seconds` (default `5`;
`0` cancels at once) is how long it gets before its task is cancelled. A turn
running tools is cancelled at once. Stopping it a second time while it has its
grace cancels it at once. See [Sessions](sessions.md).

```toml
[task_runtime]
turn_cancel_grace_seconds = 5
```

### Agent delegation and provenance

An `[[agents]]` entry's `[agents.subagents]` block (or the global
`[agents_defaults.subagents]`, which an entry overrides field by field) governs
which agents it may spawn and how it is prompted to:

```toml
[[agents]]
id = "coordinator"
created_via = "template"        # operator | template; set by agents add / agents team create
created_by = "team"             # the template or role name
[agents.subagents]
allow_agents = ["researcher", "writer", "reviewer"]   # unset = today's behaviour, [] = own kind only, ["*"] = any
delegation_mode = "prefer"      # prefer | suggest | off; unset = no delegation guidance
```

`delegation_mode` adds a `## Delegation` section to the agent's system prompt
naming the enabled agents in `allow_agents`; it is prompt text only and never
changes tool policy or what `sessions_spawn` allows. `created_via` and
`created_by` are informational. All three are optional and omitted from the file
when unset. `agents` and `agents_defaults` are owner-only: an agent's own
connection cannot write them (`agents_defaults` as a whole root, so no field
under it either). `created_by` is required when `created_via = "template"`.
The delegation block never lists the built-in `main`. See [Agents](agents.md#agent-team-preset).

### Subagent lanes

At most `[subagents] max_concurrent_children` (default `2`; `0` = no
per-parent limit) children of one parent session run at once; further spawns
wait in spawn order. An agent's own `subagents.max_concurrent_children`
overrides it. `agentos agents team create` and `team.create` from chat set it
on the new coordinator to its number of specialists, at most
`max_nested_concurrency + max_concurrency - subagent_reserved_slots` (the most
child runs the pools below hold at once; 6 by default). See
[Agents](agents.md#the-whole-team-at-once).

Child runs (subagents, ACP harness runs) have a pool of their own on top of
the shared one: `[task_runtime] max_nested_concurrency` (default: the value of
`max_concurrency`) slots across all parents that only children use. A child of
a parent whose turn is still running takes a nested slot first, so a parent
waiting on its children cannot starve them; any other child takes a shared
slot first and a nested one when the shared slots open to children are taken.
In the shared pool a child always leaves `[subagents] subagent_reserved_slots`
(default `2`, at most `max_concurrency - 1`) free, so a user's own message
does not wait behind children. A child keeps the slot it got until it ends.
Whatever the per-parent limit and however deep the nesting, running turns
never exceed `max_concurrency + max_nested_concurrency`. See
[Sessions](sessions.md).

```toml
[task_runtime]
max_concurrency = 4
# max_nested_concurrency = 4   # default: max_concurrency

[subagents]
max_concurrent_children = 2
# subagent_reserved_slots = 2  # shared slots children never take
# max_retries = 3              # sessions_spawn(retry_of=...) retries per task
```

`[subagents] max_retries` (default `3`, `0`-`20`) caps how often a parent may
start the next attempt of a failed child with `sessions_spawn(retry_of=...)`;
past it the spawn is refused with `RETRY_LIMIT_REACHED`. It bounds one
`retry_of` chain, not how often a task is delegated: a fresh `sessions_spawn`
of the same task starts a new chain. Only the owner may change it: an
agent's own config writes are refused. See
[Sessions](sessions.md#retrying-a-child).

`max_nested_concurrency`, `turn_cancel_grace_seconds`,
`max_concurrent_children` and `subagent_reserved_slots` are read when the
gateway starts; a change takes effect after a restart.

### Session access and per-agent skills

`[session_access]` limits which sessions an agent's session tools reach and
which agents may spawn or message each other. Your own CLI and web
console are exempt; the defaults change nothing. Details:
[Sessions](sessions.md#session-access).

```toml
[session_access]
visibility = "all"        # all (default) | agent | tree | self
agent_to_agent = true     # false: no cross-agent spawn, send or read
allow_pairs = []          # [[from, to], ...]; "*" matches any; empty = every pair
max_exchange_hops = 8     # depth of one exchange of sessions_send messages (1-64)
max_exchange_messages = 32  # sessions_send calls in one exchange, in all (1-1000)
control = "tree"          # tree (default) | pairs | none: who may steer or stop a turn
control_pairs = []        # [[from, to], ...] for control = "pairs"; "*" matches any
```

The two `max_exchange_*` limits bound sessions that keep messaging each other
and apply to every caller; see
[Sessions](sessions.md#getting-an-answer-from-another-session).
`control` says which sessions an agent may steer, preempt or stop
(`sessions_send(mode="steer" | "preempt")`, `sessions_cancel`,
`subagents steer`): the ones it spawned (`tree`), those and the agent pairs
in `control_pairs` (`pairs`), or none. A subagent drives only what it
spawned; under `pairs` one spawned with `peers=true` may also drive the other
members of its spawn group when a pair names their agents. A turn you started yourself is never
driven by a session; see
[Sessions](sessions.md#steering-and-stopping-another-session).

An `[[agents]]` entry's `skills` list (`None` by default = every skill, `[]` =
none) narrows the skills offered to that agent; see
[Durable Agents](agents.md#per-agent-skills). Both are refused to an agent's
own config RPC writes and take effect after a gateway restart.

### Interrupted turns

A turn that a gateway restart or crash cut short is resumed on the next boot
from what its transcript shows; one whose last tool calls have no recorded
result resumes with read and status tools only. `[task_runtime]
resume_interrupted_turns` (default `true`) controls this; `false` only reports
interrupted turns (a note in the session, `/ready` `turn_recovery`,
`agentos doctor`). See [Gateway: interrupted turns](gateway.md#interrupted-turns).

```toml
[task_runtime]
resume_interrupted_turns = true
```

Read: [`features/memory.md`](features/memory.md)

## Context Compaction

When a session's request nears the model's context window, the oldest history
is folded into one summary exchange. The trigger is `preflight_compact_ratio`
(default 0.85) of the context window, or the provider's request budget when
that is tighter.

```toml
[compaction]
summary_timeout_seconds = 45.0   # bound on the summary call (auxiliary task "compaction")
proactive = true                 # compact between turns, in the background
proactive_ratio = 0.70           # ...once the history reaches 70% of the trigger
proactive_idle_seconds = 20      # ...after the session has been idle this long
estimate_calibration = true      # scale the size estimate by what providers report
```

- **Proactive compaction.** After a turn ends with the history at
  `proactive_ratio` of the trigger or more, AgentOS compacts the session in the
  background, so the next turn does not wait for the summarizer. The job waits
  until the session has been idle for `proactive_idle_seconds` (default 20,
  0 = at once) before it calls the summarizer, so a quick follow-up does not
  pay for a summary it throws away. A turn that starts first wins: the
  background result is dropped and the check runs again when that turn ends.
  When a turn cancels a summary already in progress, the wait doubles for that
  session (up to 300 s) until a job completes. A job that has already
  persisted is never cancelled; one whose session was reset or truncated
  meanwhile is skipped quietly. Subagent and cron sessions are never compacted this
  way. The in-turn check stays as the safety net. `proactive = false` turns
  the background job off.
- **Estimate calibration.** The request size is estimated as characters / 4,
  which over-counts against what providers bill. Per provider and model,
  AgentOS keeps a running ratio of the provider's reported input tokens to its
  own estimate and, after two calls, scales the estimate by it (clamped to
  0.7-1.25), so compaction does not fire early. Usage the provider marks as
  estimated and requests carrying images or documents are not counted. `estimate_calibration = false`
  uses the raw estimate.
- **Summary format.** The summary has fixed sections: Goal, Constraints and
  preferences, Done, In progress, Blocked, Key decisions, Next steps, and
  Critical context (exact paths, commands, numbers and IDs). A later
  compaction hands the previous summary to the summarizer as the base to
  revise, so finished work stays under Done instead of being summarized away.
  Below the model's text AgentOS appends the files the compacted tool calls
  read (`read_file`, `read_spreadsheet`, `pdf`) and modified (`write_file`,
  `edit_file`, `apply_patch`), merged with the previous summary's lists and
  capped to the newest 20 of each. Shell commands are not parsed for paths.
  The in-turn, the proactive and the manual (`/compact`, `sessions.compact`)
  compaction all write this format. A manual compaction revises the newest
  stored summary, and from then on only the revision is replayed, not the two
  side by side; if its summarizer call fails, the earlier summary is kept and
  replays on its own. Summaries stored before this behaviour existed replay
  as they always did.
- When the summarizer fails or times out, a deterministic digest bounded to an
  eighth of the context window is used instead, so a compaction still shrinks
  the history.

## Auxiliary Model

Not every provider call belongs to a turn. Analysing a document the user
attached and describing an image are work AgentOS initiates on its own behalf.
These run against the `[auxiliary]` model rather than the agent's:

```toml
[auxiliary]
provider = ""            # empty = reuse [llm]
model = ""               # empty = reuse [llm]
timeout_seconds = 120.0

[auxiliary.tasks.vision]
model = "openai/gpt-4o-mini"
```

Point it at something cheap when these tasks do not need your main model. Tasks
currently in use are `document`, `vision`, `session_title`, `suggest_next`,
`learning_review` (the background learning review; see
[Learning review](#learning-review-and-skill-curator)),
`compaction` (the in-turn context summary; it defaults to the router's cheapest
text tier and is bounded by `[compaction] summary_timeout_seconds`) and
`memory_recall` (proactive recall's deep lane, which inherits the chat model
rather than `[auxiliary]`; see [Memory Configuration](#memory-configuration)).
A task with a capability requirement wants its own entry, since a text-only
model cannot describe an image.

Resolution runs highest-first: `AGENTOS_<TASK>_MODEL` (for example
`AGENTOS_VISION_MODEL`), then `[auxiliary.tasks.<task>]`, then a
capability-aware default such as the router's image-capable tier, then
`[auxiliary]`, then `AGENTOS_LLM_MODEL`, then `[llm]`. An install that sets
none of this keeps using the `[llm]` model exactly as before.

These calls are billed to the session that triggered them and are additionally
tracked under an `aux:<task>` scope, so `agentos cost` can separate what the
agent spent answering from what the runtime spent on its own.

### Session titles

A new chat session is named from its first message — whether it started in the
web console, the desktop app or a channel such as Telegram: the `session_title` task
asks the auxiliary model for a 3–6 word title in the user's language, and the
result lands in the session's `display_name`. With no task override it prefers
the router's cheapest text tier (`c0`, else `c1`) so titling never waits on a
slow thinking model, where the web console, the
desktop app and `agentos sessions` all read it. It only names sessions that
still carry a placeholder (`WebChat` or the short id); a name you typed, or one
the agent set with `session_rename`, is never overwritten. The title is
generated off the turn path, so sending is never slowed down, and open clients
receive a `sessions.changed` event with `reason = "renamed"` when it lands.

```toml
[sessions]
auto_title = true                 # AGENTOS_SESSIONS_AUTO_TITLE=false to disable
auto_title_timeout_seconds = 30.0

[auxiliary.tasks.session_title]
model = "openai/gpt-4o-mini"      # or AGENTOS_SESSION_TITLE_MODEL
```

If the model is unreachable the first clause of the message is used instead,
so a session still gets a readable name.

### Session goals

`/goal` keeps a session working on an objective until a judge model (the
`goal_judge` auxiliary task, preferring the router's cheapest text tier) says it
is done. The `[goals]` section bounds it; see
[Session goals](sessions.md#session-goals) for how it behaves.

```toml
[goals]
enabled = true                  # AGENTOS_GOALS_ENABLED=false to turn the feature off
default_max_turns = 20          # per goal, overridable with /goal --max-turns N
resume_after_restart = false    # true: goals stay active across a gateway restart
judge_timeout_seconds = 45.0

[auxiliary.tasks.goal_judge]
model = "openai/gpt-4o-mini"    # or AGENTOS_GOAL_JUDGE_MODEL
```

### Suggested next prompt

When a turn finishes, the chat input in the web console, the desktop app and
`agentos chat` shows the message you are most likely to send next as grey
placeholder text. `Tab` takes it into the input and `Enter` sends it; typing
anything else ignores it. Clients ask for it with the `chat.suggestNext` RPC
once they see the turn end, and the `suggest_next` task answers from the last
user message and reply, preferring the router's cheapest text tier like
session titles do. A turn that errored or was aborted gets no suggestion and
costs no call, and the answer is cached per reply, so several clients open on
one session share a single call. There is no fallback: if the model is
unreachable or has nothing useful to offer, the normal placeholder stays.

```toml
[sessions]
suggest_next = true                  # AGENTOS_SESSIONS_SUGGEST_NEXT=false to disable
suggest_next_timeout_seconds = 15.0

[auxiliary.tasks.suggest_next]
model = "openai/gpt-4o-mini"         # or AGENTOS_SUGGEST_NEXT_MODEL
```

## File Checkpoints

`[checkpoints]` controls the pre-change workspace snapshots described in
[File Checkpoints and Rollback](tools-and-sandbox.md#file-checkpoints-and-rollback).
They are on by default and need `git` on the PATH.

```toml
[checkpoints]
enabled = true            # AGENTOS_CHECKPOINTS_ENABLED=false to turn off
max_files = 20000         # a workspace with more files is not checkpointed
max_total_mb = 512        # ... or more content than this
max_file_mb = 10          # a single larger file is left out of snapshots
retention_days = 14       # older checkpoints are pruned
max_per_workspace = 100   # ... as are those beyond the newest N per workspace
timeout_seconds = 20.0    # budget for one snapshot; past it the tool runs unprotected
```

Every key also reads `AGENTOS_CHECKPOINTS_<KEY>`. Changes apply to turns that
start after the gateway reloads the config. Snapshots live under
`<state dir>/checkpoints/`; delete that directory to drop them all.

## ACP Coding Harnesses

`[acp]` controls how AgentOS drives external coding harnesses (Claude Code,
Codex, Gemini CLI, Cursor, ...) over the Agent Client Protocol. The defaults
work without any `[acp]` table; nothing starts until the agent spawns an ACP
session or you run `agentos acp run`.

```toml
[acp]
enabled = true
default_agent = "claude"
allowed_agents = ["*"]
permission_mode = "ask"
agent_permission_modes = {}
# owner_worktree_mode = "approve-all"   # unset: follows permissions.mode
non_interactive_permissions = "fail"
approval_timeout_s = 900
turn_timeout_s = 0
max_concurrent = 8
persistent_idle_s = 1800
# state_dir = "~/.agentos/state/acp"
isolate_codex_home = true
install_missing_adapters = true
stream_delivery = "live"
allowed_cwds = []

[acp.agents.cursor]
command = "agent"
args = ["acp"]
env = {}
```

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | `false` refuses ACP spawns and `agentos acp run`. |
| `default_agent` | `"claude"` | Harness used when `sessions_spawn(runtime="acp")` names none. |
| `allowed_agents` | `["*"]` | Harness ids the agent may launch; `*` = any. |
| `permission_mode` | `"ask"` | Who answers harness permission prompts: `ask` (approval queue), `approve-reads`, `auto` (everything but a command that cannot be taken back, which is asked), `approve-all`, `deny-all`. |
| `agent_permission_modes` | `{}` | Per AgentOS agent id, the `permission_mode` of the harnesses that agent spawns, in place of `permission_mode` (`agentos config set acp.agent_permission_modes '{ researcher = "approve-all" }'`, which replaces the whole table). Every harness turn runs under the strictest of the mode it was spawned with and the modes this table (or `permission_mode`) gives its agent and the agent that sent it now, so removing an entry reaches existing sessions on their next turn; a gateway-wide `deny-all` overrides every entry. An entry applies to every chain that runs as that agent, not only those you start. An agent at `approve-all` or `auto` must spawn with `worktree = true` or into `allowed_cwds` (where the harness starts; it is not contained there). Owner-only like `permission_mode`, and refused to an `unbound` connection too. |
| `owner_worktree_mode` | unset | The mode of a harness that works in a managed git worktree (`worktree = true`) for a chain you started yourself (console, desktop, CLI or your own DM) when its agent has no `agent_permission_modes` entry. Unset, it follows that turn's [`permissions.mode`](#permissions), and so does such a chain's harness in an `allowed_cwds` directory: under Auto the harness edits and runs commands without asking except for a command that cannot be taken back (`auto`); under Bypass nothing is asked (`approve-all`); under Ask it gets no exemption and runs under `permission_mode`, so each prompt comes to you. The mode is worked out from the turn each time it is read and is never written to the config file or kept on the session. A value here always wins over the turn's mode for managed worktrees (`"approve-all"` never asks, `"ask"` asks per edit and command) and puts `allowed_cwds` directories back on `permission_mode`. The live workspace and every chain you did not start keep `permission_mode` whatever the turn's mode (Bypass does not make them `approve-all`); a gateway-wide `deny-all` wins over this too. Owner-only, refused to an `unbound` connection, read by the next spawn and turn. |
| `non_interactive_permissions` | `"fail"` | `ask` with nobody to answer: `fail` the turn or `deny` the request. A subagent in a chain you started yourself (console or your own DM) is answered by you; see [Subagents and teams](acp-agents.md#subagents-and-teams). |
| `approval_timeout_s` | `900` | Seconds an `ask` prompt waits before it is rejected. |
| `turn_timeout_s` | `0` | Wall-clock limit per harness turn; `0` = none. |
| `max_concurrent` | `8` | Live harness sessions per gateway (1-64). |
| `persistent_idle_s` | `1800` | Seconds a `persistent` harness process may sit idle before it is stopped; the session stays and its next turn reloads the conversation (`session/load`). Only for a harness that advertises `loadSession`, and never with a turn queued or running, a reply or wake owed to it, a prompt open or a child running. Background processes the harness started (a dev server, a watcher) end with it. `0` keeps idle processes. |
| `state_dir` | unset | Overrides `<state>/acp` (session records, leases, logs, Codex home, worktrees). |
| `isolate_codex_home` | `true` | Give Codex its own `CODEX_HOME` with your login copied in and the session directory trusted. |
| `install_missing_adapters` | `true` | Allow the `npx -y` / `uvx` adapter download on first use. |
| `stream_delivery` | `"live"` | `live` streams the harness's text into the child session as it arrives; `final_only` sends the answer once at the end. |
| `agents.<id>.command` / `args` | unset | Replace the built-in launch command for that harness, or add a new harness id. |
| `agents.<id>.env` | `{}` | Extra environment for that harness only. |
| `allowed_cwds` | `[]` | Extra directories a harness may use as `cwd`; otherwise `cwd` must be inside the agent workspace or a managed worktree. The workspace suits read-only work in a read-only `harness_mode`; list a project here for a harness that writes (`agentos config set acp.allowed_cwds '["~/Code/my-app"]'`, which replaces the whole list). |

```sh
agentos config set acp.permission_mode approve-reads
agentos config set acp.default_agent codex
agentos acp doctor
```

Changes apply after a gateway restart. Read: [`acp-agents.md`](acp-agents.md)

## Setup

```toml
[setup]
auto_apply = "operator"        # "operator" | "all" | "never"
console_remember_days = 30     # 1-90
```

`auto_apply` decides what happens to a `propose_setup` request from chat (an agent
asking to create agents, a team, a chat route, session access). With `"operator"` (the
default), your own request is **applied at once** and can be undone: the turn
was started by you on a proved surface (the desktop app, an unlocked
web console, the CLI, or a direct message from a channel's `setup_approvers`) and the
session runs with unrestricted authority (exec without approval, no sandbox, no tool
policy, workspace lockdown, write-deny globs or restricting ceiling; see
`[permissions]` below). Every other request waits for approval, and so does a change
that only the console may decide (the requesting agent's own access or routes, or wider
`session_access`): that stays a pending card, one click away. `"all"` also applies those
at once from a console, desktop or CLI turn (never from a chat DM). `"never"` keeps
approval for every change. Permission mode `auto` (the default) qualifies as unrestricted
although a shell there still asks before a secret file and can never touch the config file; see
[`agents.md`](agents.md#applied-at-once). The gateway announces every automatic apply in
the requesting session (and in the chat, for a direct message). `console_remember_days`
is how long a browser you unlocked stays remembered after its last use (sliding, never
more than 90 days after it was unlocked); see [`web-ui.md`](web-ui.md#remembered-browsers).
`[setup]` is owner-only: an agent, or a console that has not proved it is you,
cannot change it. See [`agents.md`](agents.md#set-up-agents-from-chat).

## Permissions

```toml
[permissions]
mode = "auto"   # "ask" | "auto" | "bypass"
```

| Key | Default | Meaning |
| --- | --- | --- |
| `mode` | unset, which means `"auto"` | The one permission setting, for work you started (console, desktop, CLI, your own direct message, your scheduled jobs and their subagents). `"ask"`: every file change and command asks first. `"auto"`: ordinary work runs; commands that cannot be undone and secret files ask. `"bypass"`: nothing asks except moving money. AgentOS's own vault, owner secret and config file are refused in every mode. See [Permission modes](approvals-and-permissions.md#permission-modes). |
| `auto_judge` | `false` | Opt-in, in `auto` only. When `true`: before a command that cannot be undone asks you, a small model call (auxiliary task `permission_judge`) reads the message you typed for this turn and the command, and lets the command run without a prompt when it is plainly what you asked for and touches only what you named. It can only replace that prompt: anything else, a model that fails or is slow, and every turn you did not type yourself (scheduled jobs, subagents, queued turns) ask as before. A forwarded, voice or merged message, a turn another message has followed, and a command with a shell expansion, a pipe, a second command or `sudo` are never judged. Never used for secret files or moving money. `false` (the default): `auto` always asks. See [The Auto judge](approvals-and-permissions.md#the-auto-judge). |

The older keys still load, so an existing config keeps working:

| Key | Default | Meaning now |
| --- | --- | --- |
| `default_mode` | `"bypass"` | Read only when `mode` is unset: `"off"` and `"on"` are `ask`, `"bypass"` is `auto`, `"full"` is `bypass`. `"off"` with no `mode` also keeps your turns under the sandbox (the posture `agentos sandbox on` writes). |
| `cron_default_mode` | `"bypass"` | Has no effect on a run: an `agent_turn` cron job with no mode of its own runs with no shell and no file writes, whatever this says. Give a job a mode with `agentos cron add/update --mode` (see [`cli.md`](cli.md#letting-a-cron-job-run-shell-based-skills)). Still accepted so existing configs load, and still read by the checks on who may run or edit a job that sets no mode, which treat it as running at this one. |
| `owner_dm_mode` | unset | Your own direct message on Telegram, Slack or Discord (a sender in that channel entry's `setup_approvers`). Unset, it follows `mode` but never above `auto`: `ask` asks in the chat with Approve / Deny buttons, `auto` and `bypass` both run as `auto`. An explicit value is honoured: `"on"` is `ask`, `"bypass"` is `auto`, `"off"` treats it like anyone else's chat (unattended, a call that needs approval fails). See [Your own direct message](approvals-and-permissions.md#your-own-direct-message). |

`[permissions]` is owner-only: an agent's config write is refused, and
`owner_dm_mode` is refused to a console that has not proved it is you as well.

## Sandbox and Permissions

Inspect or change posture:

```sh
agentos sandbox status
agentos sandbox on       # sandboxed posture; clears permissions.mode
agentos sandbox full     # host execution, permissions.mode = "bypass"
agentos sandbox bypass   # host execution, permissions.mode = "auto"
agentos sandbox reset    # the default, same as `agentos sandbox bypass`
```

```toml
[sandbox]
reap_detached = false   # Linux, host exec_command: stop what a command detached at its end
```

| Key | Default | Meaning |
| --- | --- | --- |
| `reap_detached` | `false` | Linux, `exec_command` on the host (sandbox off, or a denial you approved): when the command ends, also stop every process it detached from its process group (`setsid cmd &`, a daemonising server), and say how many in the result. Off so build servers and services dev tools daemonise on purpose (Bazel, Gradle, `pg_ctl start`, `tmux new -d`) survive between calls. Costs about 10 ms per command. See [Timeouts and leftover processes](tools-and-sandbox.md#timeouts-and-leftover-processes). |

`[sandbox]` is owner-only: an agent's config write is refused, and a file edit
is held until you run `agentos config reload`. Restart the gateway to apply it.

Single-shot automation permissions:

```sh
agentos agent --permissions ask -m "Read the repo and summarize it"
agentos agent --permissions auto -m "Make a local patch and run tests"
```

For unattended automation that must stay inside a workspace:

```sh
agentos agent \
  --workspace /path/to/project \
  --workspace-lockdown \
  --scratch-dir /path/to/project/.scratch \
  -m "Investigate and propose the smallest fix"
```

Read: [`tools-and-sandbox.md`](tools-and-sandbox.md)

## Safety Configuration

Controls prompt-ingress safety scanning and untrusted workspace containment:

```toml
[safety]
wrap_untrusted_workspace = true
injection_scan_mode = "report"   # "report" | "enforce" | "off"
```

- `wrap_untrusted_workspace` (default `true`): Wraps files read from untrusted workspace directories with safety bounding markers to mitigate prompt-injection framing in workspace files.
- `injection_scan_mode` (applied to bootstrap workspace files, not all ingress):
  - `report` (default): Scans those files and logs detected patterns without changing the content; the turn still runs.
  - `enforce`: Redacts matched content from untrusted workspace files before it reaches the prompt; the turn still runs.
  - `off`: Disables prompt-injection scanning.

`[safety]` is TOML-only; there is no environment-variable override for these keys.

## Spend Budgets

Money ceilings with a hard stop, so a runaway loop or subagent fan-out cannot
burn an unbounded amount overnight. Every value is US dollars of estimated
model spend (or the provider-billed figure, when the provider reports one).

```toml
[budgets]
enabled = true          # master switch; keeps the numbers but suspends enforcement when false
session_limit = 5.0     # hard stop once one session reaches this
session_warn = 4.0      # one-shot warning for that session
daily_limit = 50.0      # hard stop for gateway-wide spend on the current UTC day
daily_warn = 40.0       # one-shot warning for that day
turn_reservation = 0.25 # headroom held for each in-flight turn (0 disables)

[budgets.agent_daily_limit]
main = 20.0

[budgets.channel_daily_limit]
telegram = 10.0
```

`agent_daily_warn` and `channel_daily_warn` take the same per-key shape as
their `*_limit` counterparts.

- Nothing is enforced by default: every ceiling is unset on a fresh install,
  and `enabled = true` only means "apply the ceilings you have configured".
- A turn that starts at or above a hard limit is refused before any provider
  call, with a `budget_exceeded` error naming the scope and the number. The
  refusal is recorded in the session transcript, and the user message that
  triggered it is rolled back rather than left as a reply-less turn.
- Ceilings are re-checked between iterations *within* a turn as well, so a
  single turn with a long tool loop stops at the ceiling instead of running
  to completion past it.
- A `*_warn` threshold does not stop the turn. It surfaces a
  `budget_warning` once per session (session scope) or once per UTC day
  (daily scopes), so a long session does not repeat the same alert every turn.
- A warn threshold above its own hard limit is rejected at load time — it
  could never fire. So are two spellings of one scope key (`default` and
  `main`, `Telegram` and `telegram`), which would otherwise silently drop one
  of the two numbers.
- Spend is tracked in a ledger persisted at
  `~/.agentos/state/spend_ledger.db` (keyed per UTC day for the daily scopes,
  per session for the session scope), so a ceiling survives a gateway restart
  — a runaway overnight loop cannot be reset by a crash-and-respawn.
- Subagent turns run through the same gate, and their spend is attributed to
  the parent agent id, so a fan-out is bounded by the agent and daily
  ceilings rather than multiplying past them.
- Admission *reserves* as well as checks. Spend is only recorded as a turn
  burns tokens, so children dispatched at the same moment would otherwise all
  read the same pre-fan-out total and all clear the same ceiling. Each admitted
  turn holds `turn_reservation` dollars (default `0.25`) against every scope
  its session bills to, and the hold is released the moment the turn ends —
  including on error, cancellation, and an abandoned turn. It therefore bites
  only within that much of a limit, and only on turns that overlap: a ceiling
  is never shrunk for turns that run one after another. Set
  `turn_reservation = 0` to reserve nothing. The re-check *inside* a turn
  weighs recorded spend only, so a turn is never stopped by its own
  reservation.
- Changing a ceiling requires a gateway restart to take effect. `budgets.*` is
  not on the live-reload allowlist, so both `agentos config` and the Web UI
  report `restart_required` when you change one. Restart before relying on a
  new ceiling — a limit written while the gateway is running is not yet
  enforcing.
- Enforcement fails open. If the ledger cannot be read or written, the
  shortfall is logged (`usage_tracker.ledger_*`) and turns keep running: a
  budget check is never the reason a gateway stops working. Reads reconcile
  the persisted row against in-process accounting by taking the larger of the
  two, so a dropped write cannot quietly retire a ceiling within a run.

`[budgets]` is TOML-only; there is no environment-variable override for these
keys. An agent's connection cannot change the ceilings through any config
RPC (see [Editing the file while the gateway runs](#editing-the-file-while-the-gateway-runs)).

## Gateway Binding

Foreground:

```sh
agentos gateway run --listen 127.0.0.1 --port 18791
```

Managed:

```sh
agentos gateway start --json
agentos gateway status   # shows both the CLI and running-gateway versions
agentos gateway stop
agentos gateway restart
```

`agentos gateway status` reports the installed CLI version and the running
gateway's version; when they differ it appends a mismatch line advising a
restart (typically after `agentos upgrade --no-restart` or a manual package
upgrade).

Bind precedence:

1. `--listen`
2. `--bind`
3. `--bind-mode`
4. `AGENTOS_LISTEN`
5. `AGENTOS_GATEWAY_HOST`
6. `[gateway] bind`
7. config host
8. `127.0.0.1`

```toml
[gateway]
bind = "loopback"          # loopback | lan | tailnet | custom; unset = use `host`
public_origin = ""         # e.g. "https://agent.example.com" for a public console
config_reload = true       # apply edits to this file without a restart
```

| Key | Default | Meaning |
| --- | --- | --- |
| `gateway.bind` | unset | `loopback` = `127.0.0.1`; `lan` = `0.0.0.0` (token auth required); `tailnet` = the `tailscale ip -4` address plus `127.0.0.1`, never a wildcard (startup fails when Tailscale is unavailable); `custom` = the `host` key. Unset keeps `host` in charge. `--listen` / `--bind` count as `custom`. Restart to apply. |
| `gateway.public_origin` | `""` | The browser origin a public deployment is opened at. Joins the origin allowlist and the `Host` guard. Required before the Control UI starts on a specific public address. Restart to apply. |
| `gateway.config_reload` | `true` | Watch the config file; see [Editing the file while the gateway runs](#editing-the-file-while-the-gateway-runs). |

Browser access follows one origin policy on every bind (allowlist, then
private same-origin, then a loopback origin on a local socket); see
[Gateway → Browser origins](gateway.md#browser-origins).
`cors.allowed_origins` entries join that allowlist; its old default `["*"]`
adds nothing, and CORS never answers `*`. Environment overrides:
`AGENTOS_GATEWAY_GATEWAY__BIND`, `AGENTOS_GATEWAY_GATEWAY__PUBLIC_ORIGIN`,
`AGENTOS_GATEWAY_GATEWAY__CONFIG_RELOAD`.

### OpenAI-compatible endpoints

```toml
[gateway.http]
chat_completions = false     # serve GET /v1/models and POST /v1/chat/completions
max_body_bytes = 4194304     # 4 MiB per request body
read_timeout_s = 60          # seconds for the request body to arrive
max_concurrent_completions = 8  # completion requests in flight at once
```

| Key | Default | Meaning |
| --- | --- | --- |
| `gateway.http.chat_completions` | `false` | Serve the OpenAI-compatible endpoints ([HTTP API → OpenAI-compatible endpoints](http-api.md#openai-compatible-endpoints)). The gateway token then runs any agent's turns through them. The routes are added at startup: if it was off when the gateway started, turning it on needs a restart. Turning it off by reload answers `404` at once, and if it was on at startup, turning it back on by reload works again. |
| `gateway.http.max_body_bytes` | `4194304` | Largest request body, by `Content-Length` and by the bytes that actually arrive (chunked bodies too); past it `413`. Only text is accepted, so 4 MiB holds about a million tokens of history; raise it for a client that sends more. 1 KiB to 100 MiB. |
| `gateway.http.read_timeout_s` | `60` | How long the body may take to arrive; past it `408`. It does not limit how long the agent's turn runs. |
| `gateway.http.max_concurrent_completions` | `8` | How many `POST /v1/chat/completions` requests may be in flight at once, across the gateway; one more is `429` (`code: "rate_limit_exceeded"`). The same number also caps how many request bodies may be uploading at once. Each holds a connection for up to 15 minutes while its agent works. 1 to 256; applies on reload. |
| `gateway.http.api_keys` | `[]` | Keys for these endpoints only, so a client never holds the gateway token. Up to 64 `[[gateway.http.api_keys]]` entries, each a unique `name` (letters, digits, `.`, `_`, `-`) and `key_hash` (`sha256:` and 64 hex digits, never the key itself); `agentos gateway api-key <name>` makes a key and prints its entry. An optional `agents` list of agent ids limits the key to those agents; unset allows every agent, and an empty list is a config error. An optional `rate_limit_per_minute` (at least 1) caps the completion requests made with the key. `own_sessions = true` keeps the key to the sessions it created itself; unset, it can continue any session these endpoints created. Token mode only. Applies on `agentos config reload`. See [HTTP API → OpenAI-compatible endpoints](http-api.md#openai-compatible-endpoints). |

The gateway refuses to start (and a config write is refused) when
`chat_completions = true` and `auth.mode = "none"`, unless the gateway is
bound to loopback **and** `[gateway] public_origin` is unset: a tunnel or
reverse proxy on the same host reaches the gateway from loopback, so a
declared public origin means the endpoints would be open to anyone. Use
`auth.mode = "token"` for anything but a private loopback gateway.

`gateway.http` is an owner-only setting: an edit of the file is held until
`agentos config reload`, and no config RPC writer without the owner's proof
(an agent, or a connection holding only the gateway token) may change it.
Environment overrides: `AGENTOS_GATEWAY_GATEWAY__HTTP__CHAT_COMPLETIONS`,
`AGENTOS_GATEWAY_GATEWAY__HTTP__MAX_BODY_BYTES`,
`AGENTOS_GATEWAY_GATEWAY__HTTP__READ_TIMEOUT_S`,
`AGENTOS_GATEWAY_GATEWAY__HTTP__MAX_CONCURRENT_COMPLETIONS`.

## Gateway Control

The gateway can restart itself in place on request (`/restart` in a chat, the
`gateway.restart` RPC, `agentos gateway restart`; see
[Gateway](gateway.md#when-to-restart)). Who may ask depends on the surface:

```toml
[gateway_control]
chat_restart = false   # /restart from paired channels and the agent's gateway tool
```

- You, on a Control surface — the web console, the desktop app, the CLI —
  can always restart the gateway. You already hold `updates.apply` and
  `config.patch`, which are strictly more powerful.
- A paired channel sender (`/restart` on Telegram, Discord, Slack, …), a
  connection bound to an agent, and the agent's own `gateway` tool are refused
  unless `chat_restart` is `true`. Any paired sender may restart once it is;
  there is no owner or admin tier.
- An OpenAI-compatible API turn and the work it starts never get the `gateway`
  tool, whatever `chat_restart` says: neither `restart` nor `config_get` is
  available there.

`chat_restart` defaults to `false`. Changing it requires one restart of the
gateway (`agentos gateway restart`, or `/restart` from the web console), after
which chat restarts are accepted. `gateway_control` is an owner-only
setting: no agent connection (bound or unbound) may write it through a config
RPC, and a file edit of it is held like the trading limits (see
[Editing the file while the gateway runs](#editing-the-file-while-the-gateway-runs)), so an agent
cannot switch on its own restart. Environment override:
`AGENTOS_GATEWAY_GATEWAY_CONTROL__CHAT_RESTART=true`. In-place restart is not
available on Windows.

## Scheduler

```toml
[scheduler]
startup_agent_delay_seconds = 120   # 0 = run missed agent jobs at boot
```

Cron jobs missed while the gateway was down are caught up at boot (at most 5,
staggered over 10 seconds). Missed agent jobs — an agent turn, or a main-session
system event — wait `startup_agent_delay_seconds` first so they do not compete
with channel start-up for the model; reminders and script jobs run at once. The
wait is stored as the job's next run time, so `agentos cron list` shows it.
Restart the gateway after changing it. Environment override:
`AGENTOS_GATEWAY_SCHEDULER__STARTUP_AGENT_DELAY_SECONDS=300`. See
[Scheduling](scheduling.md#sleep-restarts-and-clock-changes).

## Subscription Quota Deferral

```toml
[usage]
quota_defer_pct = 90   # 0-100; 0 = scheduled runs never wait
```

A scheduled agent run that would use a Claude Code or Codex subscription waits
for the window to reset when the latest fresh reading of its 5-hour or weekly
window is at or over this share. A job uses a subscription when its agent runs
on `claude_cli` / `codex_cli`, or when its harness grant names `claude` /
`codex`. The value is read at each run, so `agentos config reload` applies it.
Only you can change it: agents are refused, and so is an unbound connection.
See
[Usage and Cost](usage-and-cost.md#subscription-quota-windows).

## Usage History Retention

```toml
[usage]
retention_days = 0   # 0 = keep for good (default)
```

How many days of the per-call usage history (`usage.db`) the gateway keeps.
Older rows are deleted for good, in the background. Restart the gateway after
changing it; only you can. See
[Usage and Cost](usage-and-cost.md#usage-per-day).

## Update Notifications

On commands that connect to the gateway, the CLI checks PyPI at most once every
24h and, if a newer release of `use-agent-os` exists, prints a one-line notice
on stderr suggesting `agentos upgrade`. Similarly, the Web UI queries the gateway
on connection and, if an update is available, shows an **Update available**
badge in the status menu and a dismissible notice linking to Settings › Updates.
The check is silent on failure and is suppressed in CI, on non-interactive CLI runs
(no TTY), or via environment flags.

```toml
[updates]
notify = true   # set false to silence the "new release available" notices
```

`updates.notify` defaults to `true`. Set it from the setup UI (Finish step →
Updates), with `agentos config` (a `config.patch` on `updates.notify`), or by
editing the config file directly. The state file
`~/.agentos/state/update_notice.json` tracks the last check times (namespaced per surface,
e.g. `cli`, `webui`) for throttling; delete it to force a re-check. To silence the notices
for a single run/session without changing config, set `AGENTOS_NO_UPDATE_NOTICE=1`.

## Observability

AgentOS provides Prometheus metrics exposition, OpenTelemetry (OTLP) trace export, and automatic log retention pruning under the `[observability]` table:

```toml
[observability]
metrics_enabled = true
metrics_path = "/metrics"
otlp_enabled = false
otlp_endpoint = "http://localhost:4318"
otlp_headers = {}
otlp_service_name = "agentos"
activation_ping = false
log_retention_days = 14
log_retention_max_total_mb = 500
log_retention_sweep_interval_s = 3600.0
```

- **Prometheus Metrics**: `metrics_enabled` (default `true`) exposes Prometheus metrics at `metrics_path` (default `"/metrics"`). Core metrics (`agentos_queue_depth`, `in_flight_turns_total`, `turn_cancellations_total`, `queue_full_errors_total`) are exported with bounded cardinality.
- **OTLP Trace Export**: `otlp_enabled` (default `false`) sends trace events as OTLP spans over HTTP to `otlp_endpoint` (e.g. OpenTelemetry Collector).
- **Activation ping**: `activation_ping` (default `false`) turns on an anonymous, opt-in ping. Exactly what it sends, and what it never sends, is in [telemetry](telemetry.md). `DO_NOT_TRACK=1` always disables it.
- **Log Retention**: `log_retention_days` (TTL) and `log_retention_max_total_mb` (total size cap) bound disk growth in `~/.agentos/logs`. Background sweeps run every `log_retention_sweep_interval_s`.

## Image Flows

`[flows]` configures the Image Flows engine (the desktop's Flows editor,
`agentos flows`, and the agent tools `flow_list` / `flow_run`):

```toml
[flows]
enabled = true              # off: every run is refused and the agent tools are hidden
max_concurrent_runs = 1     # 1-8 runs at once; the rest wait in a FIFO queue
agent_cost_limit_usd = 0.50 # flow_run above this estimate (or an unknown one) asks for approval
cache_max_mb = 500          # node cache, least recently used evicted first
```

Env overrides use a single underscore after the section:
`AGENTOS_FLOWS_ENABLED`, `AGENTOS_FLOWS_MAX_CONCURRENT_RUNS`,
`AGENTOS_FLOWS_AGENT_COST_LIMIT_USD`, `AGENTOS_FLOWS_CACHE_MAX_MB`. Image
provider keys and base URLs are not repeated here: flows use
`[image_generation.providers.surplus]` (`SURPLUS_API_KEY`), `.openrouter`
(`OPENROUTER_API_KEY`) and `.openai` (`OPENAI_API_KEY`), whatever
`[image_generation].enabled` says (that flag only gates `image_generate`).
See [`flows.md`](flows.md).

## Downloads, Web Push and Direct Tool Calls

```toml
[artifacts]
legacy_session_key_urls = true    # keep the deprecated ?sessionKey= download URLs this release

[push]
web_enabled = true                # browsers may subscribe to approval notifications
vapid_subject = "https://useagentos.dev"   # VAPID `sub`: a mailto: or https: contact

[tools.invoke]
allow = []                        # tools lifted off POST /api/v1/tools/invoke's hard deny list

[tools.node]
enabled = false                   # the agent's node tool, for turns you typed yourself
```

| Key | Default | Meaning |
| --- | --- | --- |
| `artifacts.legacy_session_key_urls` | `true` | `false` makes `/api/v1/artifacts/{id}?sessionKey=` and `/api/v1/attachments/{sha256}?sessionKey=` answer `404`. Clients use ticketed URLs from `artifacts.download`; see [HTTP API](http-api.md#ticketed-downloads). |
| `push.web_enabled` | `true` | Web Push for approvals. The VAPID key pair is generated once into `<state_dir>/web_push_vapid.json` (0600); subscriptions live in `<state_dir>/web_push.sqlite`. |
| `push.vapid_subject` | `https://useagentos.dev` | Contact push services may use to reach the sender. |
| `tools.invoke.allow` | `[]` | Exact tool names `POST /api/v1/tools/invoke` may run although it would refuse them (not declared read-only, or on its name floor). The configured `[tools]` policy still applies. File-only: config RPC writes cannot add an entry. |
| `tools.node.enabled` | `false` | `true` gives the agent the [`node` tool](remote-access.md#the-agents-node-tool) in a turn you typed at the desktop app, the console or the CLI, and in no other turn. With the `coding`, `messaging` or `minimal` profile, also add `node` to `tools.allow`. It runs `notify` and `clipboard.write` on a node you approved them for, under your permission mode, and never a dangerous command. File-only: a config RPC write cannot turn it on. Owner-only, refused to an `unbound` connection. |

The first three are read per request and `tools.node.enabled` at every call:
no restart.

## Plugins

```toml
[plugins]
enabled = []                      # names of installed plugins to load at boot
```

| Key | Default | Meaning |
| --- | --- | --- |
| `plugins.enabled` | `[]` | Installed plugins (entry point group `agentos.plugins`) the gateway imports at boot and lets register tools and owner-only gateway methods. Empty: plugins are only listed by `agentos doctor` and `plugins.list`, and no plugin code is imported. |

Enabling a plugin runs its code inside the gateway process with the gateway's
authority, outside the sandbox and the approval gates, so list only plugins
you trust like AgentOS itself. `plugins` is an owner-only setting: an agent's
connection cannot change it, and a file edit is held until
`agentos config reload`. It is read at startup: restart the gateway to apply
a change. A plugin that fails to load is skipped and reported, never fatal.
See [Enabling a plugin](cli.md#enabling-a-plugin) for the entry point
contract and how plugin tools are named and gated.

## Inbound Webhooks

```toml
[hooks]
token = "<long random secret, not the gateway token>"
rate_limit_per_minute = 60        # per hook name; 429 beyond it
max_sessions_per_hook = 1         # distinct sessions one hook may deliver into per hour

[hooks.routes.github]             # POST /api/v1/hooks/github
agent = "main"
session_key = ""                  # empty: agent:main:hook:github
template = "PR {{ payload.pull_request.title }} was {{ payload.action }}"

[hooks.lifecycle]                 # shell commands, run with a time budget
startup = []
shutdown = ["/usr/local/bin/backup-agentos"]
pre_restart = []
```

- `hooks.token` admits `POST /api/v1/hooks/agent`, `/wake` and `/<name>`
  (`Authorization: Bearer` or `X-AgentOS-Hook-Token`). The gateway token is
  refused there, and a hooks token equal to it disables the routes. Unset: the
  routes answer `404`. Wrong tokens are throttled by `[auth.rate_limit]` in a
  budget of their own: a sender that keeps guessing is locked out of the hooks
  (`429`), not out of the gateway.
- A route's `template` fills `{{ payload.a.b }}` placeholders (dotted paths,
  list indexes like `commits.0.id`) from the posted JSON; no expressions. Empty:
  the body's `message`, else the JSON body itself. A route's `session_key` is
  the only way to deliver into an existing conversation; a caller may only
  choose a key under `agent:<agent>:hook:`.
- `[hooks.lifecycle]` commands run through `/bin/sh -c` without the gateway's
  credentials in their environment, with `AGENTOS_LIFECYCLE_EVENT` and
  `AGENTOS_LIFECYCLE_REASON` set. Budgets: `startup` 10 s, `shutdown` 5 s,
  `pre_restart` 10 s, shared by every command and in-process hook of that event.
  They need a POSIX shell: on Windows each one is logged as failed
  (`gateway.lifecycle_hook_failed`) and not started.
- `hooks.token` and `hooks.lifecycle` are file-only: `config.set`,
  `config.patch` and `config.apply` refuse to set a token or add a command
  (clearing them is allowed).

Route names are 1-64 of `a-z 0-9 _ -` and cannot be `agent` or `wake`. Hooks
settings apply on the next request. See [HTTP API → Inbound
webhooks](http-api.md#inbound-webhooks).

## GitHub Work

```toml
[work]
enabled = false                   # answer GitHub mentions as tickets
accept_mode = "observe"           # observe | off: comments without a mention
agent_id = "helper"               # an agent of its own, never main
max_runs_per_day = 20             # mentions accepted in any 24 hours

[work.github]
repo = "acme/site"                # one repository, owner/name
gh_config_dir = "~/.config/gh/agentos-helper"   # where gh keeps that account's login
account_id = 1234567              # the agent account's numeric id
poll_seconds = 60                 # 15 to 3600
allowed_users = [{ id = 7654321, login = "alice" }]
```

| Key | Default | Meaning |
| --- | --- | --- |
| `work.enabled` | `false` | Read the repository's comments and answer mentions. |
| `work.accept_mode` | `observe` | A comment by an allowed person that does not mention the agent: `observe` records "would accept", `off` records nothing. Neither starts a run. |
| `work.agent_id` | none | The agent that answers. `main` and `trading` are refused, and so is an agent with skills: it needs `skills = []`. |
| `work.max_runs_per_day` | `20` | Mentions accepted in any 24 hours, 1 to 500. More are refused with `daily_limit`. |
| `work.github.repo` | none | The repository, as `owner/name`. |
| `work.github.gh_config_dir` | none | `GH_CONFIG_DIR` for the agent account's own `gh` login. A folder under `~/.config/gh/`. |
| `work.github.account_id` | none | That account's numeric id. Nothing is read or posted while `gh` is signed in as another account. |
| `work.github.poll_seconds` | `60` | Seconds between reads. Failures back off up to 30 minutes. |
| `work.github.allowed_users` | `[]` | Who may ask. Only `id` counts; `login` is a note for you. |

`[work]` is an owner-only setting: an agent's connection and a connection that
does not prove it is you cannot change it, and a file edit is held until
`agentos config reload`. It is read at startup. Once a change is approved,
nothing is read, run or posted until you restart the gateway. Setup steps, the reasons it may refuse to start, and what a reply can
contain: [GitHub work](github-work.md).

### Changes of the code

```toml
[work.change]
enabled = true                    # false by default
allowed_users = [{ id = 7654321, login = "alice" }]
check_command = ["make", "test"]
```

With `[work.change]` an allowed person can ask for a change of the code in an
issue. You read it before anything is published. It needs a gateway on Linux with
`git`, `bubblewrap` and a user session with systemd. Read
[Changing code](github-work.md#changing-code) before you switch it on: it was tested with a
simulated GitHub.

| Key | Default | Meaning |
| --- | --- | --- |
| `work.change.enabled` | `false` | Allow requests for a change. While it is `false`, such a comment is a question like any other. |
| `work.change.allowed_users` | `[]` | Who may ask for one, as in `work.github.allowed_users`. Everybody here has to be in that list too. |
| `work.change.check_command` | `[]` | The command that checks a finished change, as a list of arguments. Required. |
| `work.change.check_read_paths` | `[]` | Folders the check may read besides the change, by absolute path. |
| `work.change.check_timeout_minutes` | `10` | Longest check, 1 to 60. |
| `work.change.run_timeout_minutes` | `20` | Longest turn that writes a change, 5 to 60. |
| `work.change.max_runs_per_day` | `5` | Requests accepted in any 24 hours, 1 to 100, besides `work.max_runs_per_day`. More are refused with `change_daily_limit`. |
| `work.change.max_diff_kb` | `256` | Largest change, 16 to 512. |

The table is left out of a config the gateway writes while it has these
defaults: releases before 2026.12.30 refuse a file that has it.

## Raw Config Editing

For advanced settings, inspect `agentos.toml.example` and edit the active
config file directly. Use CLI commands for routine provider, router, search,
channel, and sandbox changes because they avoid common key-shape mistakes.

### Editing the file while the gateway runs

With `[gateway] config_reload = true` (the default) the gateway checks the
active config file every 2 seconds and, once a change has been still for half
a second, applies it like a config write from the console: validated, applied
in place, hot settings live at once. Settings that are only read at startup
(bind, channels, sandbox, memory backend, middleware, and anything not on the
audited live list) are recorded as pending instead: `agentos doctor` reports
`gateway.config.restart_pending` and the console gets a `config.changed`
event listing `hot` and `restartRequired` paths. Restart to apply those.

**Owner-only settings are held.** A change to `trading`, `hooks`,
`tools` (including `tools.invoke` and `tools.node`), `permissions`, `sandbox`, `auth`,
`safety`, `workspace_dir`, `workspace_strict`, `acp.permission_mode`,
`acp.agent_permission_modes`, `acp.owner_worktree_mode`, `acp.non_interactive_permissions`,
`acp.agents`, `acp.allowed_agents`,
`acp.allowed_cwds`, `acp.install_missing_adapters`, `gateway_control`, `mcp`,
`plugins`, `skills.install_policy`, `browser.binary_path`, `browser.cdp_port`,
`browser.attach_confirmed`, `browser.allow_unsafe_evaluate`, `cors`,
`control_ui.allowed_origins`, `gateway.bind`, `gateway.public_origin`,
`gateway.http`, `state_dir`, `work` or `observability.otlp_*` is never applied from a file
edit alone: the file is one same-user write away for an agent's shell on a
host without the OS sandbox, and the config RPCs refuse an agent those
settings. The running values stay, the gateway logs `config.reload_held`,
`config.changed` carries the paths under `held` (`status: "held"` when
nothing else changed), and `agentos doctor` reports
`gateway.config.reload_held`. Apply them yourself with
`agentos config reload` (refused from an agent's session).

**Refused to an agent's connection.** Besides the settings above, a
connection the gateway recognizes as an agent's (an agent token, a process
the gateway spawned, an exec window) cannot change where model and embedding
calls go -- `llm.base_url`, `llm.proxy`, `agentos_router.judge_base_url`,
`agentos_router.jev.base_url`, `memory.embedding.base_url` and its
`remote`/`ollama` variants, `memory.provider.mem0.*_base_url`, the image,
audio and X search `base_url`s, `search_proxy`, `search_use_env_proxy` -- a
provider profile's `base_url`/`proxy`/`router.judge_base_url`, a channel's
endpoint (`api_base`, `webhook_url`, `gateway_url`, `command_request_url`,
`imap_host`/`imap_port`, `smtp_host`/`smtp_port`, the `agent_id` that
answers it, and `setup_approvers`, who may approve a setup proposal from it; a new
channel keeps the defaults), the spend ceilings (`budgets`), the agent definitions (`agents`,
and the `agents.create`/`agents.update`/`agents.delete` RPCs, which fail with
`agent.operator_required`) or the routing bindings (`bindings`, and
`agents.bindings.add`/`agents.bindings.remove`). Your web console (unbound on loopback), the
desktop app and your own CLI keep them, and a file edit of them applies as
before. `permissions.owner_dm_mode` (how much your own direct message may do) and `[work]`
(who on GitHub may ask) are refused to an unbound connection too, like `[setup]`: change it from a console
that proved it is you, the CLI or the config file.

**A restart does not apply them either.** The gateway keeps the values of
the owner-only settings as you last approved them in
`~/.agentos/config-approval.toml` (`0600`, a sensitive path the agent cannot
touch). At boot, a setting the file holds differently from that approval
runs on the approved value, the gateway logs `config.boot_held_operator_only`
and `agentos gateway run` prints the held settings; they stay held across any
number of restarts until you run `agentos config reload` from your own
terminal. With a gateway running that applies the file there; with none
running it records the file's values as approved for the next start
(`agentos config reload --config <path>` names another file). The approval
moves forward on its own when you change a setting through a config RPC, the
console, or `agentos config set` / onboarding while no gateway runs; a write
never approves an edit somebody else had already left in the file. The first
boot without an approval file adopts the file as it is. An unreadable approval
file stops the gateway at boot (restore it, or delete it to approve the file
as it is now). The active config file and `<state dir>/config.toml` are also
sensitive paths: an agent's shell and file tools cannot read or write them,
nor the `<name>.backup.<stamp>` copies a config write leaves beside them.
The same settings cannot be written into `.env` through `agentos env set`,
the console or an agent tool (`AGENTOS_TRADING_*`,
`AGENTOS_GATEWAY_SANDBOX__*`, ...): edit `.env` by hand if you mean it.

An edit that does not parse or validate never replaces the running config: the
gateway keeps its last good settings, logs `config.reload_skipped`, sends
`config.changed` with `status: "invalid"`, and `agentos doctor` reports
`gateway.config.reload_skipped` until a good save (fixing the file back to
the running settings sends `config.changed` with `status: "recovered"`). `--listen` / `--port`
overrides and runtime-only secrets (an auto-generated token, keys from the
environment) carry over a reload. The gateway's own writes are recognized and
cause no reload.

When `config_reload` is off, restart after changing the file. Either way, check:

```sh
agentos doctor
agentos gateway status
```

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
