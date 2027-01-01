# Usage and Cost

AgentOS records token usage and estimated cost from the running gateway.
Use the cost view after routed, tool-heavy, channel, or long-context work to
understand where model spend is going.

## Requirements

Cost inspection uses the gateway:

```sh
agentos gateway status
```

If the gateway is not running:

```sh
agentos gateway run
```

## Show Cost

```sh
agentos cost
```

The default view lists session/model rows with input tokens, output tokens, and
estimated cost. The rows come from the per-call history described in
[Usage per Day](#usage-per-day): usage recorded since the upgrade that added it,
one row per session and model (split further by tool or skill when a call ran
under one). `--start-date`/`--end-date` are UTC days; a range or filter that
matches nothing is an empty report. Before the first call is recorded, the
report falls back to each session's lifetime totals, which cannot be filtered
by date, tool or skill. Under the table a dim line names the basis: the date
of the first recorded call, or that the figures are lifetime session totals
(the `usage.cost` answer carries the same as `source`, `records` or
`session_totals`, and `recordedSince`, epoch milliseconds or `null`).
At most 500 breakdown rows come back, most recent first, so an unfiltered
report over a long history stays bounded; `--limit <n>` (1–5000) raises or
lowers that cap. When more rows match, the answer carries `truncated: true`
and the CLI says so under the table (CSV and exports warn on stderr, so the
data stays parseable); `totalCostUsd` still covers every matching row, not
just the ones shown. The `usage.cost` RPC takes the same cap as its `limit`
param and always answers with the `truncated` flag and the `limit` it
applied (`/api/usage` carries both next to its merged `breakdown`). When a call in
the date range [could not be recorded](#usage-per-day), the answer carries
`missedCalls: true`, the total reads "at least $…" and a line under the table
says that the figures may be too low (on stderr for CSV). Which session or
agent made the lost call is not known, so the other filters do not change this;
for lifetime session totals it is always `false`. A read
of `usage.db` that fails is an error (`usage.history_unavailable`), never the
lifetime totals, unless the file is corrupt: that file is
[moved aside](#usage-per-day) and the report starts over.

An agent's shell presents its agent token, so `agentos cost` there reports
that agent's own usage only; asking for another agent, or for a session key
that is not that agent's, is refused with `usage.operator_required`. Every
other connection the gateway counts as an agent's is refused the same way,
as with `usage.daily`. That includes your own terminal while an agent's shell
command is still running (an open agent shell outranks your operator secret):
the error says so; run `agentos cost` again once the command ends.

## Group by Model

```sh
agentos cost --by-model
```

Use this when Pilot Router is enabled and you want to see which models carried
the recent workload.

## Group by Day or Agent

```sh
agentos cost --daily
agentos cost --by-agent --start-date 2026-12-01 --end-date 2026-12-31
agentos cost --daily --tz Europe/Berlin
```

Both cover a date range (the last 7 days by default) with days cut in this
machine's time zone, and print the sums described in
[Usage per Day](#usage-per-day). The total covers every recorded call in the
range, whatever the number of sessions. Days before the first record are shown
as "not recorded". See [`cli.md`](cli.md#cost-diagnostics-and-replay) for the
options.

## Use JSON Output

```sh
agentos cost --json
agentos cost --by-model --json
agentos cost --daily --json
```

JSON output is useful for local dashboards, regression checks, and automated
reports.

## Usage per Day

The gateway records every billed model call with its time (UTC), session,
agent, model, tokens and cost in `~/.agentos/state/usage.db`. That covers chat
turns, subagent turns, scheduled jobs and CLI-backed providers alike, and a
turn that is stopped mid-reply still keeps the calls it already made. Rows are
written on a background thread, so recording never slows a turn; a write that
fails is logged and dropped. At most 10,000 rows wait for that thread; past
that the oldest is dropped, with a warning. A graceful stop writes what is
waiting, for up to 5 seconds, and logs any rows it could not write. The
history is not removed when a session is deleted.

A day without calls shows as zero. A day whose calls could not be recorded (the
write failed, or the row was dropped) shows as not recorded, in the console's
chart and in `agentos cost --daily`. When some of a day's calls were recorded,
it shows their figures, which are then too low. The gateway keeps the time of
each lost row in memory until it can write it to `usage.db`: it tries again
after the next call, every 30 seconds while idle, and when it stops.

The spend ledger behind the budget ceilings (`spend_ledger.db`) shows other
gaps. When it has more spend for a UTC day than the history has, calls were
made that day that the history does not have: an older AgentOS version ran
after a downgrade, or the gateway was killed before it wrote them. That day is
marked the same way. The ledger does not know the hour, so in another time zone
both local days that share the UTC day show as not recorded, unless they have
calls of their own. The day of the first record is not checked.

Some gaps leave nothing to go by, so the day still shows as zero:

- the gateway ran with an in-memory session store, which writes neither file;
- the lost calls cost nothing (a free or unpriced model), so the ledger has no
  spend for them;
- the older version is from before the spend ledger.

By default the history is kept for good. To keep only the last days of it:

```toml
[usage]
retention_days = 365   # 0 (default) = keep everything
```

The gateway then deletes older rows in the background, after it records a call
and at most every 6 hours. A deleted row cannot be brought back. The space is
used again for new rows; the file itself does not shrink. Reports treat days
before the oldest remaining row as not recorded, not as zero. Spend ceilings
(`[budgets]`) and per-session totals are kept elsewhere and do not change.
Restart the gateway after changing the value. Only you can change it: agents
are refused, and so is an unbound connection.

If SQLite reports `usage.db` as corrupt ("file is not a database" or
"database disk image is malformed"), the gateway renames it to
`usage.db.corrupt-<UTC time>` in the same directory, starts an empty
`usage.db` and logs one warning, `usage_tracker.corrupt_db_moved_aside`, with
the new name. Nothing is deleted. Reports then start over from the next
recorded call, as on a new install. A locked, missing or unreadable file is
never renamed, and a rename that fails leaves the file in place.

The web console's Home ("today") and Usage pages (the 7, 14 and 30 day ranges)
read these records through the `usage.daily` RPC:

| Param | Meaning |
| --- | --- |
| `startDate`, `endDate` | Inclusive `YYYY-MM-DD` dates. Default: the last 7 days ending today. At most 400 days. |
| `timeZone` | Where a day starts: an IANA name (`Europe/Berlin`) or a UTC offset (`+07:00`). Default `UTC`. |
| `utcOffsetMinutes` | The caller's current offset east of UTC, used instead when this host cannot resolve the `timeZone` name (a legacy alias such as `Asia/Saigon` that a slimmed system tz database leaves out). The answer's `timeZone` then names the offset. |

A fixed offset is applied to the whole range, so when the range crosses a DST
change, the days on the other side of it are cut an hour off.

The answer lists every day of the range (`days`, zero where nothing ran; a day
with `missedCalls: true` had calls that could not be recorded, so its zeros
mean "not recorded" and other figures on it are too low; so are the totals
and splits of a range with such a day, and the pages and `agentos cost` mark
both as incomplete), the
range's totals and its split by model (`models`, with the number of sessions
each served), and `recordedSince`: the time of the first record. Usage from
before that (an upgrade from a version without this record) exists only as
per-session totals and is never placed on a day. `recording` is `false` when
the gateway keeps no history (an in-memory session store). Cost is the
provider-billed amount where the provider reported one and the pricing-table
estimate otherwise.

![Usage, last 7 days: spend by day, with the days before the first record drawn as not recorded](assets/usage-per-day/usage-7-days-light.png#gh-light-mode-only)
![Usage, last 7 days: spend by day, with the days before the first record drawn as not recorded](assets/usage-per-day/usage-7-days-dark.png#gh-dark-mode-only)

![Home: today's tokens and spend](assets/usage-per-day/home-today-light.png#gh-light-mode-only)
![Home: today's tokens and spend](assets/usage-per-day/home-today-dark.png#gh-dark-mode-only)

Right after an upgrade, before the first record, both pages keep the
per-session lifetime totals and say that per-day records start with the next
turn:

![Usage before the first record: lifetime totals and a note](assets/usage-per-day/usage-before-first-record-light.png)

![Home before the first record: "Usage, all time" and a note](assets/usage-per-day/home-before-first-record-light.png)

`usage.daily` is a Control read. Usage across every agent is the user's, so a
connection the gateway recognizes as an agent's (its token, a process it
spawned, an open agent shell) is refused with `usage.operator_required`.

### Usage per agent

The `usage.daily` answer also splits the same window by agent (`agents`): one
row per agent id with `agentId`, `inputTokens`, `outputTokens`,
`cacheReadTokens`, `cacheWriteTokens`, `totalTokens`, `costUsd`, `modelCalls`
and `sessions` (distinct sessions that made a call), costliest first (ties:
most calls first, then by id). The rows' tokens, calls and cost add up to the
range's totals (cost up to rounding to 6 decimals per row). A call is recorded
under the agent its session key names (`agent:<id>:…`, with the id normalized
as everywhere else: lowercased, other characters turned into `-`). Scheduled-job
runs (`cron:` keys) and any other key without an `agent:` prefix count as
`main`, whichever agent runs them, so the `main` row can include another
agent's scheduled jobs and its Sessions link does not list those runs. A row
written with no agent id, which only older records or a hand-edited `usage.db`
can have, is grouped under `agentId` `""` and shown as "Unattributed"; it is
never dropped, so the split always adds up. The `sessions` figures need not
sum to the total: a session with both unattributed and attributed rows counts
under both.

The Usage page shows this as a **By agent** panel: each agent's share of
spend, tokens, sessions and cost, sortable by any column (spend, highest first,
by default); each agent keeps its colour when the rows are re-sorted. An
agent's name links to the Sessions page filtered to that agent
(`/sessions?agent=<id>`). For All time, the panel groups the sessions in range
(their lifetime totals) by the agent of each session key instead. The CSV
export carries an `agent` column, read from each session key the same way.

The page refreshes when a session changes (a turn ends, a run starts or
stops), at most once every 5 seconds, and still polls every 60 seconds while
the tab is visible as a fallback. While sessions keep changing, each visible
Usage tab asks for at most one `usage.status` and one `usage.daily` every 5
seconds, and a refresh never cancels one still in flight. A hidden tab stops
listening. Figures move when a model call is recorded, not token by token.

What is not covered:

- Turns run by a coding-agent harness (ACP sessions) update their session's
  totals but are not yet written to the per-call records, so they are missing
  from `usage.daily`, the By agent panel and the spend by day (tracked in
  issue #4477).
- Process CPU and memory of agents or harness children are not tracked; the
  Usage page shows tokens and cost only.

## Report What Routing Saved

```sh
agentos cost savings
agentos cost savings --start-date 2026-08-01 --end-date 2026-08-31
agentos cost savings --pdf ~/pilot-router-savings.pdf
```

`agentos cost` shows what you spent; `agentos cost savings` shows what the
[Pilot Router](features/agentos-router.md) avoided spending. It reads the local
decision log instead of the gateway, so it works with the gateway stopped, and
`--pdf` writes a branded one-page report you can send on.

The baseline is the most expensive model configured in `[router.tiers]` — what
every routed turn would have cost on your top tier. Only input tokens are
priced, at list rates, so the dollar `saved` figure is an estimate of the
input-side difference, not a full-turn saving. Input read from the prompt
cache is counted at the full input price, so the real difference can be
smaller. It is a list-price estimate: `actual` is the whole turn,
`top tier = actual + saved`, and the percentage is `saved` over that estimated
total, not a percentage of a real bill. It covers routing alone: tool-result
projection, short-reply enforcement, prompt-cache savings and thinking mode
are excluded. See
[`cli.md`](cli.md#agentos-cost-savings) for the full option list.

## What to Check First

| Signal | What it can mean |
| --- | --- |
| Many rows for premium models | Router policy or task shape may be escalating more often than expected. |
| High input tokens | Long history, large tool results, or large prompt/tool schema surfaces may dominate cost. |
| High output tokens | The task may need tighter instructions or a smaller response format. |
| Cost concentrated in one session | Inspect that session before changing global configuration. |

## Lower Cost Safely

Start with router and diagnostics:

```sh
agentos configure router --router recommended
agentos diagnostics on
agentos cost --by-model
```

For large tool results, read:

- [`features/tool-compression.md`](features/tool-compression.md)
- [`features/compaction-and-cache.md`](features/compaction-and-cache.md)

For simple one-shot automation, bound the run:

```sh
agentos agent --max-iterations 20 --timeout 600 -m "Bounded task"
```

## Cap Spend with a Hard Stop

Cost views are after the fact. To bound spend while it happens, set ceilings in
`[budgets]`:

```toml
[budgets]
session_limit = 5.0
daily_limit = 50.0
daily_warn = 40.0
```

A turn that starts at or above a hard limit is refused before any provider call
with a `budget_exceeded` error (turn outcome `budgetLimited`), and ceilings are re-checked between iterations
so a long tool loop stops at the ceiling too. A `*_warn` threshold raises a
one-shot warning without stopping the turn. Spend is persisted to
`~/.agentos/state/spend_ledger.db`, so a ceiling survives a gateway restart.
Per-agent and per-channel ceilings use `[budgets.agent_daily_limit]` and
`[budgets.channel_daily_limit]`.

Each admitted turn also holds `budgets.turn_reservation` dollars (default
`0.25`) of headroom until it ends, so a concurrent subagent fan-out cannot
clear one ceiling several times over against the same snapshot.

See [`configuration.md`](configuration.md#spend-budgets) for the full key list.

## Subscription Quota Windows

A Claude Code or Codex subscription has a 5-hour window and a weekly window.
Runs on these subscriptions (coding harnesses spawned with
`sessions_spawn(runtime="acp")`, and agents on the `claude_cli` / `codex_cli`
providers) report how much of each window is used, and AgentOS keeps the
latest reading per harness and account:

```sh
agentos usage quota
agentos usage quota --json
```

The web console shows them on the **Usage** page, and the desktop app in the
**Jobs** panel. Each window shows the share used, when it resets, where the
reading came from and how old it is.

Where the readings come from, all offline:

- **Claude Code:** the `rate_limit_event` line that `claude -p --output-format
  stream-json` prints (`claude_cli` provider runs). For a harness run, the
  ACP adapter forwards that event on a `usage_update`, under the
  `_claude/rateLimit` key of its `_meta`; nothing else in `_meta` is read, so
  tool output cannot pass for a reading.
- **Codex:** the `token_count` event with `rate_limits` that Codex writes into
  its session file (`$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl`), read
  after each harness turn and each `codex_cli` turn. An ephemeral `codex_cli`
  run (no stored session) writes none.

AgentOS calls no usage service: until a run reports a window, the window
shows nothing. No online usage endpoint is implemented.

The account is the CLI's own config directory when it is moved off the default
(`CLAUDE_CONFIG_DIR`, `CODEX_HOME` in the gateway's environment), otherwise
`default`. A Codex harness running in AgentOS's isolated Codex home uses a copy
of your login, so its readings count for your default account; one given its
own `CODEX_HOME` (an `[acp.agents.codex] env` override) counts for that
directory. Readings are kept in `~/.agentos/state/usage/quota.json` (mode
0600).

A reading no CLI could give is dropped: a share over 1000 %, a time more than
5 minutes ahead of the gateway's clock, or a reset further after the reading
than the window lasts (6 hours for the 5-hour window, 8 days for the weekly
one). A share over 100 % shows as 100 %.

A window's share used only grows until the window resets, so a reading is a
lower bound until its reset time. After the reset time passes, the reading is
**stale**: it says nothing about the new window. A reading without a reset
time goes stale after 6 hours.

### Scheduled runs wait for the reset

```toml
[usage]
quota_defer_pct = 90   # 0 = never wait
```

A cron job uses a subscription when its agent's model is on `claude_cli` /
`codex_cli`, or when its harness grant (`--acp`) names `claude` or `codex`.
If a fresh reading of one of those windows is at or over `quota_defer_pct`
when the job is due, the run is held back until the window resets (at most 7
days and 1 hour). That covers a run missed while the gateway was down and run
at start, and the new run a `replace` / `allow` job starts while its previous
one is still going (the running one is left alone). The run history shows a
run with status `deferred` (`cron.runs`, `cron.runOutput` and the agent's
`cron` tool `runs` say `status: "deferred"`) and the summary
`deferred: quota (<harness> <window> window at <n>% used)`. The
gateway log gets a `quota_deferred` line, and `agentos cron list` shows the
new next run time. A stale reading, or no reading, never holds a run back.
"Run now" is never held back.

Only the default account's readings are checked (the gateway's own
`CLAUDE_CONFIG_DIR` / `CODEX_HOME`, or `default`). A job whose harness runs on
another account, through a `CODEX_HOME` or `CLAUDE_CONFIG_DIR` override in
`[acp.agents.<name>] env` or a spawn's `env`, is not held back, however full
that account's windows are: its readings are recorded under that account, but
the check does not look there.

## Notes and Limits

- Cost is an estimate based on recorded runtime usage and configured pricing.
- A `claude_cli` turn runs on your Claude subscription, which is not billed per
  token. Its cost is what the same tokens would have cost on the Anthropic API
  at list price, prompt-cache reads and writes included. For how much of the
  subscription is used, see the quota windows above.
- Each call keeps the cost it was recorded with; a later price change does not
  rewrite it.
- Provider bills remain the source of truth for actual charges.
- Tool compression and routing can reduce model context cost, but they should
  be checked against task success, not only token totals.
- Diagnostics can explain why a turn routed, compacted, retried, or produced
  unusually large outputs.

Read next:

- [`features/agentos-router.md`](features/agentos-router.md)
- [`features/tool-compression.md`](features/tool-compression.md)
- [`diagnostics-and-replay.md`](diagnostics-and-replay.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
