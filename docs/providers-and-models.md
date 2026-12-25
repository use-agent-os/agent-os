# Providers and Models

AgentOS supports multiple LLM providers through one configuration surface.
You can run direct single-model mode or enable Pilot Router for tiered routing.

Use this page when you need to configure a provider, inspect model support, or
choose between direct model mode and router mode.

For a single agent, [set its provider and model](agents.md#choose-a-provider-and-model).
The provider configuration commands below change the gateway default.

## Inspect Providers

List provider metadata from the local install:

```sh
agentos providers list
agentos providers list --json
```

Show runtime provider diagnostics from the running gateway:

```sh
agentos providers status
agentos providers status openrouter --json
agentos providers status --probe-models
```

`providers list` does not require a running gateway. `providers status` does.

## Configure a Provider

Interactive (the provider steps of `agentos onboard`, skipping channels and
search):

```sh
agentos configure provider
```

`agentos onboard` runs the full first-run wizard, which also covers channels and
search.

Non-interactive onboarding-style configuration:

```sh
export OPENROUTER_API_KEY="sk-..."
agentos configure provider --provider openrouter --api-key-env OPENROUTER_API_KEY

export OPENCAP_API_KEY="ocap_..."
agentos configure provider --provider opencap --api-key-env OPENCAP_API_KEY

export SURPLUS_API_KEY="inf_..."
agentos configure provider --provider surplus --api-key-env SURPLUS_API_KEY
```

When testing OpenCAP from a source checkout, prefix both configuration and
gateway commands with `uv run` (for example, `uv run agentos gateway restart`).
This keeps the config writer and restarting gateway on the same local schema
instead of invoking an older globally installed AgentOS.

Direct provider examples:

```sh
agentos configure provider --provider openai --model gpt-5.4-mini --api-key-env OPENAI_API_KEY
agentos configure provider --provider anthropic --model claude-sonnet-4-6 --api-key-env ANTHROPIC_API_KEY
agentos configure provider --provider gemini --model gemini-2.5-flash --api-key-env GEMINI_API_KEY
agentos configure provider --provider ollama --model llama3.1
agentos configure provider --provider claude_cli --model sonnet   # Claude subscription, no key
```

Prefer environment-variable references for API keys so secrets are not written
directly into configuration files.

Leave `base_url` out of `[llm]` to use the provider's own endpoint (the one
`agentos providers list` shows); set it only for a self-hosted or regional
endpoint. A key is sent only to its own provider's host: with a provider other
than `openrouter`, a `base_url` on `openrouter.ai` (for example one left behind
after changing `provider`) is refused, and the turn fails with a message that
says what to change, before any request is made. `agentos configure provider`
replaces such a saved URL with the provider's endpoint. The one exception is
an OpenRouter key (`sk-or-...`): it is OpenRouter's own, so `provider =
"openai"` with OpenRouter's `base_url` and that key keeps working.

Once a provider has a key or key reference configured, switch the active
provider and model without prompts:

```sh
agentos providers configure openrouter --model anthropic/claude-sonnet-4
```

`providers configure` never prompts and has no `--api-key-env`; set the key
with `agentos configure provider` first.

## Onboarding-Verified Providers

This build exposes onboarding support for:

- OpenRouter (default provider)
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
- Claude Code (`claude_cli`) and Codex CLI (`codex_cli`), on a subscription:
  see [Subscription CLI Providers](#subscription-cli-providers)

The provider registry may contain additional compatible providers for advanced
or self-hosted setups. Use `agentos providers list` on your install for the
current catalog.

## Subscription CLI Providers

`claude_cli` and `codex_cli` run AgentOS turns on a vendor CLI you have
installed and logged in to, so a turn is covered by that subscription (Claude
Pro/Max, ChatGPT Plus/Pro) instead of an API key:

| Provider | CLI it runs | Log in with | Verified against |
|---|---|---|---|
| `claude_cli` | Claude Code (`claude -p`, stream-json) | `claude auth login` | Claude Code 2.1 |
| `codex_cli` | Codex CLI (`codex exec --json`) | `codex login` | Codex CLI 0.172 |

```sh
agentos configure provider --provider claude_cli --model sonnet
agentos configure provider --provider codex_cli --model gpt-6.2-sol
```

The model is whatever the CLI's own `--model` flag takes (`sonnet`, `opus`,
`haiku` or a full Claude model id; a Codex model id). There is no API key and
no `base_url`: AgentOS never reads, stores, refreshes or forwards the CLI's
credentials. It starts the binary, and the CLI uses its own login.

**The CLI is the model, AgentOS is still the agent.** This is not an
[ACP harness](acp-agents.md), where a coding agent is handed a task and works
with its own tools. Here the CLI answers as the model of the AgentOS agent:

- It gets the AgentOS system prompt and the AgentOS tools, and nothing else.
  Claude Code runs with its built-in tools off (`--tools ""`), no user,
  project or local settings (so no hooks, plugins or `CLAUDE.md`), and no MCP
  servers but the one AgentOS provides. Codex cannot drop its built-in tool
  surface, so it is fenced instead: shell, connectors (apps), web search,
  plugins, hooks and sub-agents are switched off, your `config.toml` is not
  loaded, and the run is pinned to a read-only sandbox with approvals set to
  `never`, so a built-in tool that would write or needs approval is refused
  by Codex itself.
- A tool call the CLI makes is not run by the CLI. It arrives at a loopback
  MCP server AgentOS starts for that turn, the model step ends with an
  ordinary tool call, and the AgentOS engine runs the tool the way it runs
  any other: tool policy, approvals, hooks, sandbox, transcript. The result
  goes back to the same CLI process, which was waiting, and it carries on.
  Each tool call the CLI makes is one model step in the transcript.
- [Deferred tools](configuration.md#deferred-tools): a CLI reads the tool list
  once, when it starts. Claude Code is told when `tool_search` adds a tool and
  reads the list again, so the tool can be called in the same turn. Codex
  ignores that notice, so a `codex_cli` turn is given every tool up front.
- Follow-up turns resume the CLI's own session, so only the new message is
  sent. A gateway restart does not change that. After a turn that failed or
  was cancelled, a compaction, an edited or forked history, a model change,
  or when the CLI no longer has the session, AgentOS starts a new one and
  gives it the recent conversation (`reseed_max_chars`, 12,000 characters by
  default).
- The CLI runs in an empty AgentOS directory (`<state>/provider_cli/workdir`),
  not in the agent's workspace: its own tools are off, so it has no use for
  the workspace, and it finds no project instruction files to load.

What to know before relying on one:

- **Usage and cost.** Token counts come from the CLI. `billed_cost` stays 0:
  a subscription turn is not billed per token, and the list-price figure the
  CLI prints is not a charge. Where AgentOS has a price for the model, the
  cost it shows is its own estimate of the API-equivalent price.
- **Side tasks use the CLI too** unless `[auxiliary]` or `[compaction]` name
  another provider: titles, summaries and recall each start one short CLI
  process that keeps no session. Point `[auxiliary]` at an API provider if
  you would rather not spend subscription quota on them.
- **Router.** Each has a Pilot Router tier profile of its own
  (`tier_profile = "claude_cli"` / `"codex_cli"`), picked when you switch to
  it:

  | Tier | `claude_cli` | `codex_cli` |
  |---|---|---|
  | `c0` | `haiku` | `gpt-6-luna` |
  | `c1` | `sonnet` | `gpt-6.1-terra` |
  | `c2` | `sonnet` (more reasoning) | `gpt-6.2-sol` |
  | `c3` | `opus` | `gpt-6.3-astra` |
  | `image_model` | `sonnet` | `gpt-6-luna` |

  A tier left behind by a provider switch (it names another provider's
  model) runs a model the CLI can: the same model when the CLI takes it
  (`anthropic/claude-opus-5.6` runs as `claude-opus-5-6`), otherwise the
  profile's model for that tier, so `c0` stays fast and `c3` strongest. The
  chat bar's route picker shows the model that runs, and a model picked there
  is run as picked.
- **Agent and session models** must be ones the CLI takes: `sonnet`, `opus`,
  `haiku`, a `claude-*` id for `claude_cli`; an OpenAI model id for
  `codex_cli`. Catalog spellings are converted (`claude-haiku-5.5` runs as
  `claude-haiku-5-5`). A model the CLI cannot run (an agent still set to
  `gpt-6.2-sol` on `claude_cli`) is skipped with a
  `turn_runner.explicit_model_not_runnable` warning, and the router or
  `[llm] model` picks instead. A session keeps the model its agent had when
  the session was created.
- **API-key variables are removed** from the CLI's environment
  (`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`;
  `OPENAI_API_KEY`, `CODEX_API_KEY`, `OPENAI_BASE_URL`), along with AgentOS's
  own secrets and every other credential-shaped variable, so the CLI cannot
  quietly bill an API account. `allow_api_key_env = true` passes the vendor's
  own variables through. `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN` and
  `CODEX_HOME` (where each CLI keeps its login) are left alone.
- **Sessions are the CLI's.** The conversations appear in the CLI's own
  history (under its config directory), tied to the AgentOS directory above.
- **Limits.** When the subscription's usage limit is hit the turn fails over
  to the next provider in the fallback chain, as a rate limit does. A CLI
  that is not logged in is a configuration error and is not failed over;
  `agentos doctor` and `agentos providers status` report a missing binary or
  login. A CLI that prints nothing for `fresh_timeout_s` / `resume_timeout_s`
  (10 minutes) while no tool is running is stopped and the request retried.
- **Yours to use.** This drives the official CLI under your own login on
  your own machine. Whether a given use fits your subscription's terms is
  between you and the vendor; an API-key provider is the alternative when it
  does not.

Tuning lives in `[cli_providers]`: see
[configuration](configuration.md#subscription-cli-providers).

### OpenCAP routing

OpenCAP defaults to `https://gw.capminal.ai/api/inference/v1` and uses one
OpenAI-compatible key for inference. Its public model catalog is unauthenticated.
The default direct/fallback model is the balanced `c1` model, `claude-haiku-5.5`. The `recommended`
router profile selects bare OpenCAP model IDs across
[`c0`–`c3`](features/agentos-router.md#model-tiers) and the vision route:

| Tier | Model | Role |
| --- | --- | --- |
| `c0` | `claude-haiku-5.5` (low thinking) | trivial chat, short rewrites, extraction |
| `c1` | `claude-haiku-5.5` (medium thinking) | default balanced route for normal agent work |
| `c2` | `claude-sonnet-5.5` | multi-step coding, structured reasoning, larger synthesis |
| `c3` | `claude-opus-5.5` | difficult planning, deep review, high-stakes synthesis |
| `image_model` | `claude-haiku-5.5` | image attachments, screenshots, diagrams |

`c2` and `c3` stay on the 5.5 models because OpenCAP's catalog does not list
Claude Sonnet 5.6 or Opus 5.6 yet; the other gateways' profiles use them.

These are OpenCAP's own defaults, not a copy of the Bankr profile — the two
gateways publish overlapping but different catalogs. Run `agentos models list`
against a configured OpenCAP key to see everything the gateway currently serves.

At gateway boot, AgentOS fetches the public catalog asynchronously for model
choices, capabilities, and provider-scoped cost estimates. If that fetch fails,
configured models can still run with static capability and cost fallbacks.

OpenCAP chooses the cheapest eligible upstream when no route is configured.
To restrict one model to a supported upstream, use bare model IDs and an
upstream provider ID advertised by the current live catalog:

```toml
[llm.provider_routing]
"claude-sonnet-5.5" = "provider-id-from-live-catalog"
```

AgentOS sends this as OpenCAP's provider allow-list. OpenRouter uses the same
configuration table but retains its existing preferred-order payload.

### Surplus Intelligence routing

[Surplus Intelligence](https://www.surplusintelligence.ai/) is a two-sided
marketplace for inference: sellers list endpoints, buyers get routed to the
cheapest healthy one, and settlement happens in USDC on Base. AgentOS talks to
it as an ordinary OpenAI-compatible provider using a buyer API key (`inf_...`),
so no wallet or on-chain payment support is required.

It defaults to `https://api.surplusintelligence.ai/v1`. Its model catalog is
public and unauthenticated. The default direct/fallback model is the balanced
`c1` model, `claude-haiku-5.5`. The `recommended` router profile selects bare
Surplus model IDs across
[`c0`–`c3`](features/agentos-router.md#model-tiers) and the vision route:

| Tier | Model | Role |
| --- | --- | --- |
| `c0` | `claude-haiku-5.5` (low thinking) | trivial chat, short rewrites, extraction |
| `c1` | `claude-haiku-5.5` (medium thinking) | default balanced route for normal agent work |
| `c2` | `claude-sonnet-5.6` | multi-step coding, structured reasoning, larger context |
| `c3` | `claude-opus-5.6` | difficult planning, deep review, high-stakes synthesis |
| `image_model` | `claude-haiku-5.5` | image attachments, screenshots, diagrams |

Surplus lists `claude-haiku-5.5` with a 100K context window and a 50K output
cap, where OpenCAP publishes 1M and 128K for the same id. AgentOS sizes
requests to the Surplus figures, so long sessions on `c0` and `c1` compact
sooner here than on the other gateways.

Because prices move with seller competition, cost estimates come from the live
catalog rather than a static table. At gateway boot AgentOS fetches it once and
reuses that response to seed pricing; the cache refreshes on its own TTL
afterwards. Set `AGENTOS_SURPLUS_LIVE_PRICING=0` to pin estimates to the static
table instead. If the fetch fails, configured models still run on static
capability and cost fallbacks.

Surplus routes to the cheapest eligible seller when no route is configured. To
restrict one model to particular sellers, use bare model IDs and a seller ID
advertised by the current live catalog:

```toml
[llm.provider_routing]
"claude-sonnet-5.6" = "seller-id-from-live-catalog"
```

AgentOS sends this as Surplus's provider allow-list, the same shape OpenCAP
takes.

## Model Inspection

List models:

```sh
agentos models list
```

If runtime-backed model inspection cannot connect, start the gateway:

```sh
agentos gateway run
```

For provider metadata that does not require the gateway, use:

```sh
agentos providers list
```

## Direct Model vs Router

Direct model mode:

```sh
agentos configure router --router disabled
agentos configure provider --provider openai --model gpt-5.4-mini --api-key-env OPENAI_API_KEY
```

Router mode:

```sh
agentos configure router --router recommended
```

| Mode | Use when |
| --- | --- |
| Direct model | You are testing one exact model, reproducing provider behavior, or auditing provider billing. |
| Router mode | You want normal personal-agent use where cost and task complexity vary by turn. |

For routing details, see
[`features/agentos-router.md`](features/agentos-router.md).

## Provider Health Circuit Breaker

Failover is health-aware. When the active provider returns consecutive
provider-health failures — overload / gateway 5xx, transport errors, or rate
limits — AgentOS opens a circuit breaker for that provider and sends the next
turns straight down the fallback chain instead of paying the dead provider's
timeout on every turn.

- `failure_threshold` consecutive failures open the breaker (default `3`).
  Request-shaped failures (unknown model, bad request, context overflow, auth,
  billing) never count — they say nothing about provider health.
- While open, the provider is skipped for `cooldown_seconds` (default `60`).
  Each consecutive trip doubles the window up to `max_cooldown_seconds`
  (default `600`).
- After the cooldown, exactly one turn is admitted as a half-open probe. A
  clean turn closes the breaker; another failure re-opens it with the longer
  window.
- If every provider in the chain is in cooldown, the primary is used anyway —
  a provider in cooldown still beats no provider at all.
- A per-turn model override (an explicit `model`, or one picked by the router)
  applies to the primary link. While the primary's breaker is open the turn
  runs on the fallback's own configured model instead — the same semantics as
  an ordinary failover, but now for the whole cooldown window rather than only
  after a live failure.

Tune or disable it in `agentos.toml`:

```toml
[llm.circuit_breaker]
enabled = true
failure_threshold = 3
cooldown_seconds = 60
max_cooldown_seconds = 600
```

Inspect the current state:

```sh
agentos providers status          # "circuit" column: closed | half_open | open (42s)
agentos doctor                    # provider.circuit.open / provider.circuit.half_open
curl localhost:8787/api/system/status   # circuitBreaker / circuitBreakers
```

Breaker state lives in the running gateway only; restarting clears it.

### Rate limits that say when to come back

A 429 (or an overload) whose response names a wait is backpressure, not an
outage. AgentOS reads that wait from `Retry-After` (delta-seconds or an
HTTP-date), `retry-after-ms`, or, when neither is sent, the reset header of
whichever limit is spent (OpenAI's `x-ratelimit-reset-requests` /
`x-ratelimit-reset-tokens`, Anthropic's `anthropic-ratelimit-*-reset`). Waits
are clamped to 0–300 s.

- When the wait is at most 30 s, the turn sleeps at least that long (plus up
  to 10 % jitter, capped at 1 s) and retries the **same** model, so the prompt
  cache and the price stay as they were.
- A longer wait fails over straight away. With no model to fail over to, the
  turn fails instead of retrying into the same limit.
- A rate limit with a short wait does not count toward the circuit breaker.
  One without a wait, or with a longer one, still does, and so does an
  overload / 5xx whatever it says.

### Retrying transient failures

With a fallback model configured, a request that fails before the model
produced anything (a timeout, a transport blip, an overload or a rate limit
without a short wait, an unknown model) switches to the fallback at once,
without a retry on the first model. The rules below apply to the model the
turn ends up on, to failures after output started, and to every failure when
there is no fallback.

Rate limits without a wait, overloads (HTTP 529, `overloaded_error`) and
transport blips (connection resets, 502/504/52x) are retried on the same
model. Each failed attempt gets exactly one recovery decision, which is
recorded in the turn's call log as a `turn_policy_decision` entry with the
failure kind and the chosen action (`retry`, `failover`, `compact_then_retry`
or `fail`).

- Retries are bounded by a count (`--max-provider-retries` /
  `agent_max_provider_retries`, default `6`) **and** a wall-clock budget
  (`agent_retry_budget_seconds`, default `90`). The budget counts the waits
  and the failed attempts from the first failure, each failed attempt at most
  10 s; `0` leaves only the count. The first retry is always made unless its
  wait alone is longer than the budget, so one slow failure (a long stream
  that drops) does not end the turn.
- Waits grow exponentially from 1 s, each multiplied by a random factor
  between 0.5 and 1.5, so sessions that hit the same limit together do not
  retry in lockstep.
- When either bound is reached, the turn fails over once to the next model,
  and fails if there is none.
- No failover happens after the model already streamed visible text for that
  attempt, so another model's reply is never spliced onto it.
- A timeout is retried once. If it times out again and the request is large
  (at least half of what preflight compaction lets a request grow to), the
  turn compacts older context and retries one more time; otherwise, or when
  compaction takes nothing off, it fails over to the next model, and fails if
  there is none (`agent_timeout_context_recovery`, default `true`).
- An invalid API key (HTTP 401, from any provider) is not retried. The error
  says to check the provider's credentials.

```toml
agent_max_provider_retries = 6
agent_retry_budget_seconds = 90
agent_timeout_context_recovery = true
```

The 30 s cap is `AgentConfig.rate_limit_retry_after_cap_seconds` for embedded
callers; `0` turns the behaviour off. It has no `agentos.toml` key.

## Repetitive Output Guard

A model occasionally gets stuck writing the same line, paragraph or short
phrase over and over. Left alone it streams until `max_tokens`, which costs
tokens and time and leaves a wall of repeated text. AgentOS watches the visible
text and, separately, the reasoning of every response while it streams:

- Nothing is checked until the text passes `first_check_chars` (default
  `16000`). After that a check runs each time the text has grown by as much
  again (16k, 32k, 64k, then every 64k), and each check reads only the last
  `tail_chars` (default `64000`), so the cost stays flat however long the reply
  gets.
- A check trips when the tail repeats itself exactly — the same unit at
  least `min_repeats` times in a row (default `5`), found from a
  `window_chars`-long anchor (default `60`) — or when one line repeats that
  often with only small changes between its copies, and in either case the
  loop fills at least `min_coverage` of the tail (default `0.5`).
- On a trip the engine stops reading and closes the provider stream, keeps the
  text up to the end of the first repeated copy, drops every tool call the cut
  response had started (none of them run), and logs
  `provider.repetition_detected`. The response is then continued once, like a
  response cut by the output limit, and the client gets a
  `repetition_detected` warning. A second loop in the same step ends the turn
  with the error code `repetition_detected`.
- The saved reply has the repeated part removed; a client that rendered the
  stream live already showed it until the cut.

Long legitimate output — a big table, generated code that repeats the same
boilerplate, a numbered list of hundreds of items — differs from row to row, so
it is never exactly periodic and does not trip. A response that really should
repeat one block verbatim many times (a zero-filled matrix, a template printed
50 times) can trip; raise the thresholds or turn the guard off:

```toml
[llm.repetition_guard]
enabled = true
first_check_chars = 16000
tail_chars = 64000
window_chars = 60
min_repeats = 5
min_coverage = 0.5
```

```sh
agentos config set llm.repetition_guard.enabled false
```

A cut response never reaches the provider's usage event, so AgentOS counts an
estimate for it instead: input from the request-size estimate, output from the
length of the text and reasoning it streamed (about four characters per
token). The estimate feeds the turn totals, the session usage and the
`max_turn_input_tokens` / `max_turn_output_tokens` budgets; with no
provider-billed figure the turn's cost is the pricing-table estimate.

## Provider Troubleshooting

Start with:

```sh
agentos doctor
agentos providers status
agentos diagnostics on
```

Check:

- the API key environment variable is set in the gateway process environment;
- the model id matches the provider;
- the base URL is correct for compatible APIs;
- proxy settings match your network;
- router is disabled when debugging one exact provider/model;
- the provider's circuit breaker is not open (`agentos providers status`);
- for `claude_cli` / `codex_cli`: the CLI is on the gateway's `PATH` and
  logged in for the user the gateway runs as (`agentos providers status
  claude_cli --json` shows `cli.found`, `cli.version` and `cli.loggedIn`);
- the gateway was restarted after config changes.

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
