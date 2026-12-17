# Scheduling

AgentOS scheduling lets you run recurring or one-time agent work from the
gateway. Use it for reminders, periodic summaries, status checks, channel
updates, and webhook-delivered automation.

Scheduling is managed with the `agentos cron` command group.

## Requirements

Scheduled jobs run through the gateway:

```sh
agentos gateway run
```

For long-lived local use, start the managed gateway:

```sh
agentos gateway start --json
agentos gateway status
```

## List Jobs

```sh
agentos cron list
agentos cron list --agent main
agentos cron list --json
```

Job visibility is scoped to the selected profile, not to the session that
created each job. Calls from the Control UI, CLI, or a paired channel therefore
see the same profile-wide schedule list. The creation session is retained as
delivery metadata and shown as **Created from** when available.

## Add an Interval Job

Run a prompt every hour:

```sh
agentos cron add \
  --every 1h \
  --job-kind agent_turn \
  --text "Summarize important project updates" \
  --name hourly-project-check
```

Intervals accept values such as `30s`, `5m`, and `1h`.

## Add a Cron Expression

Run on weekdays at 09:00 in a named timezone:

```sh
agentos cron add \
  --cron "0 9 * * 1-5" \
  --tz "America/Los_Angeles" \
  --job-kind agent_turn \
  --text "Prepare a short morning brief" \
  --name weekday-morning-brief
```

Use `--exact` when you do not want the default stagger.

Day-of-month and day-of-week follow the POSIX rule: when **both** fields are
restricted (neither is a bare `*`), the job fires when *either* matches. So
`0 0 1,15 * 5` runs on the 1st, the 15th, **or** any Friday. When one of the two
is `*`, the fields are ANDed as usual — `0 0 1 * *` is the 1st only, and
`0 0 * * 5` is Fridays only.

## Add a One-Time Job

```sh
agentos cron add \
  --at "2026-06-01T09:00:00+00:00" \
  --text "Remind me to review the launch checklist" \
  --name launch-checklist-reminder
```

## Job Kinds

`--job-kind` decides what actually happens when a job fires. It defaults to
`auto`, which resolves to `reminder` for normal targets, `system_event` for
`--session-target main`, and `script` when you pass `--script`.

| Kind | What fires | Spends tokens |
| --- | --- | --- |
| `reminder` | Your `--text` is delivered verbatim. Nothing else runs. | No |
| `script` | A file in `~/.agentos/scripts/` runs; its stdout is delivered. | No |
| `agent_turn` | The agent runs `--text` as a prompt and its reply is delivered. | Yes |
| `system_event` | The text is written into the main session and wakes the heartbeat. | Yes |

An `agent_turn` job can also carry a `--script`, which then runs *before* the
turn as a data collector — see [Pre-run scripts](#pre-run-scripts).

The default matters: `agentos cron add --every 1h --text "Summarize updates"`
creates a **reminder**, so it repeats that sentence every hour rather than
summarizing anything. Add `--job-kind agent_turn` when you want the agent to do
the work.

## Run a Script Instead of a Model

A `script` job is the watchdog shape — poll something on a timer, deliver a line
when it matters, stay quiet otherwise — with no LLM in the loop:

```sh
mkdir -p ~/.agentos/scripts
cat > ~/.agentos/scripts/watch-memory.sh <<'EOF'
#!/usr/bin/env bash
used=$(ps -A -o %mem | awk '{s+=$1} END {printf "%d", s}')
[ "$used" -gt 90 ] && echo "⚠ memory at ${used}%"
EOF

agentos cron add --every 5m --script watch-memory.sh --name memory-watchdog
agentos cron update <job-id> --script watch-disk.sh
```

The script path is **relative to `~/.agentos/scripts/`**. Absolute paths, `~`,
and `..` are refused, and a symlink that leaves the directory is refused at run
time — the directory is the trust boundary. `.sh` and `.bash` run under bash;
every other extension runs under the same Python interpreter as the gateway.
Pass `--workdir` to run somewhere other than the script's own directory; a
relative value is resolved against the script's directory, not the gateway's,
so `--workdir data` means `~/.agentos/scripts/data`. A workdir that does not
exist falls back to the script's directory with a warning in the gateway log.

Subdirectories under `~/.agentos/scripts/` are allowed, and `{job_id}` anywhere
in the path is replaced with the created job's own id:

```sh
agentos cron add --every 10m --script 'lp-monitor/{job_id}/tick.sh' --name lp-ratchet
```

That gives a job a directory named after itself in a single `add` — the id does
not exist until the job does, so the alternative is to create the job against a
staging path and repoint it afterwards, leaving a live job pointing at a path it
will not keep. The job it prints back carries the resolved path in its `script`
field; write the file there. A job whose stored path somehow still holds
`{job_id}` refuses to run rather than creating a directory by that name.

Arguments go through `--script-arg`, repeated once per argument:

```sh
agentos cron add --every 15m --script watch_rss.py --name hn-watch \
  --script-arg --name --script-arg hn \
  --script-arg --url --script-arg https://news.ycombinator.com/rss
```

They are passed to the script as argv with no shell in between, so a value
containing spaces or `;` stays one argument and cannot start a second command.
The Web UI takes them as one line and splits it the way a shell would.

The bundled **cron-watchers** skill ships ready-made scripts for the common
sources (RSS/Atom, a JSON endpoint, a GitHub repo) that already follow this
contract — ask the agent for it, or see
`agentos skills view cron-watchers`.

What the job does with the result:

- **stdout** → delivered verbatim, exactly as printed (capped at 16k characters).
- **no stdout** → silent run. Nothing is delivered and the run counts as a
  success, so a watchdog that prints only on trouble stays quiet.
- **a final line of `{"wakeAgent": false}`** → also treated as silence, so
  watchdog scripts written for other runtimes work unchanged. Nothing is
  delivered, but what the script printed stays on the run record, where
  `agentos cron output <job-id>` shows it.
- **non-zero exit or timeout** → the error is delivered *and* the job fails, so
  a broken watchdog cannot be mistaken for a quiet one. `--timeout` bounds the
  run (default 600s).

Secrets are masked in both stdout and stderr before delivery, and AgentOS's own
controls (`AGENTOS_GATEWAY_TOKEN` and the redaction/sensitive-path switches) are
withheld from the child process. Provider credentials are *not* — a script
inherits `OPENAI_API_KEY` and friends exactly like every other AgentOS child
process, which is what lets a watcher call a model API of its own. Set
`AGENTOS_STRIP_PROVIDER_ENV=1` to withhold those too.

**What you are accepting.** The script runs on this host as you, on schedule,
with nobody watching and no approval prompt — there is no LLM deciding what to
run, but also nothing reviewing it. Treat `~/.agentos/scripts/` as trusted as
your shell profile, and remember that anything with write access to that
directory can schedule itself. For that reason a script job can only be created
by an interactive CLI or Web caller: the in-agent `cron` tool refuses
`job_kind='script'` from a channel, which keeps a chat message from scheduling
unattended execution. For the same reason an `agent_turn` job the tool creates
from a channel is stored with `tool_policy.elevated = "off"` and its creator's
write-deny globs, so nothing later hands it a shell, or a path to write, its
creator did not have (see
[`tools-and-sandbox.md`](tools-and-sandbox.md#delegated-work-and-caller-authority)).

Script jobs never take `--mode` (or the older `--elevated`): a permission mode
only means something for a job that runs an agent turn.

## Permission Mode of a Job

An `agent_turn` job runs at a
[permission mode](approvals-and-permissions.md#permission-modes) of its own:

```sh
agentos cron add --every 6h --job-kind agent_turn --mode auto --text "Check the build and fix what fails"
agentos cron update <job-id> --mode ask
agentos cron update <job-id> --no-elevated     # no mode: no shell, no file writes
```

| `--mode` | The job's run |
| --- | --- |
| `ask` | Every file change and every command asks you first. |
| `auto` | Ordinary work runs; a command that cannot be undone or a secret file asks you. |
| `bypass` | Nothing asks except moving money. |

- **Default.** A new `agent_turn` job you create yourself (the console, the
  CLI, RPC, or the `cron` tool in your own console or CLI session) without a
  mode runs at your current mode, never above `auto`. `bypass` has to be asked
  for by name.
- **Asking.** Nobody is at the keyboard when a job fires. What the job's mode
  asks about goes to the approval queue (the console, a push notification, your
  own direct message) and the run waits for your answer, within the job's
  `--timeout`.
- **No mode.** A job stored without one (created before modes existed and never
  given `--elevated`, pinned with `--no-elevated`, created from a chat channel,
  or created while the sandboxed posture is on) has no shell and no file writes.
- **Older flags.** `--elevated` and `--elevated-mode bypass` are `--mode auto`;
  `--elevated-mode full` is `--mode bypass`. They cannot be combined with
  `--mode`. `cron list` shows the mode by name in its Mode column. Stored
  policies and the `elevated` field keep the older words: `on` is ask, `bypass`
  is auto, `full` is bypass.
  Where this page says a job is *elevated* or names `--elevated`, read "has a
  mode" and `--mode`.
- **RPC.** `cron.add` and `cron.update` accept `permissionMode`
  (`ask` | `auto` | `bypass`), and job objects carry `permissionMode` (`null`
  for a job with no mode). `default` (or empty) names no mode: on `cron.add` the
  job gets your own, never above `auto`; on `cron.update` a job that has a mode
  is set back to that, and a job without one (a chat made it, or you pinned it
  off) is left without one.
- **The `cron` tool.** In your console session the model may give a job a mode
  up to the session's own, not above it: a session in `ask` cannot schedule an
  `auto` job. Give a job a higher mode yourself with `--mode` or the job editor.

## Pre-run Scripts

The other half of the same idea: keep the script, but let an agent read what it
found instead of the user. Add `--script` to an `agent_turn` job and it runs
first, as a data collector:

```sh
agentos cron add --every 10m --name repo-triage \
  --job-kind agent_turn \
  --script watch_github.py \
  --script-arg --repo --script-arg owner/name \
  --script-arg --scope --script-arg issues \
  --text "Summarize anything here that looks urgent. Stay brief."
```

Per tick:

- **stdout** → prepended to the prompt as `## Script output`, then the turn runs
  with your `--text` after it.
- **no stdout** (or a `{"wakeAgent": false}` final line) → the turn is skipped
  entirely. No LLM call, no session, no transcript line, no delivery. This is
  what makes the pattern cheap: the agent only wakes on ticks with news.
- **non-zero exit** → the error is prepended as `## Script error` and the turn
  runs anyway, so the agent can tell the user the collector broke.

Same directory rule, same argv handling, and the same operator gate as a script
job. The script's stdout is untrusted input arriving inside a prompt — the
header says so to the model. A job with no mode has no shell and no
file writes, so that output can only steer read-only tools. On a job with a
mode it can drive real shell commands, in `auto` and `bypass` with no approval
prompt for ordinary ones: use `--no-elevated` or `--mode ask` whenever a
pre-run script reads the open internet.

## Give a Job the Browser

A scheduled `agent_turn` job has no `browser` tool by default: its tool surface is
a read-only allowlist, so the tool is filtered out even when `[browser]` is
enabled. Add `--browser` to opt one job in:

```sh
agentos cron update <job-id> --browser
agentos cron update <job-id> --no-browser
agentos cron list --json          # each job carries "browser": true | false
```

The job gets `browser` and nothing else new. The usual browser rules still
apply (`[browser] enabled`, a resolvable `agent-browser`, and
`attach_confirmed` in attach mode). Like `--delegation`, it is the owner's grant:
an agent's shell is refused with `cron.operator_required`, and a job created or
edited from a chat does not keep it. In the RPC API it is `tool_policy.browser` /
`browser`.

## Delegate to Subagents

A scheduled `agent_turn` job runs one turn with a narrow tool surface, and by
default that turn cannot start other agents. Add `--delegation` when the job is
a coordinator: a brief that an independent reviewer checks before it is
delivered, or a lead that hands parts of the work to the agents of a
[team](agents.md#agent-team-preset).

```sh
agentos cron add \
  --cron "0 7 * * *" --tz "America/Los_Angeles" \
  --agent coordinator --job-kind agent_turn \
  --delegation --timeout 2700 \
  --text "Write today's brief, then have the reviewer check every fact before you finish." \
  --name daily-brief

agentos cron update <job-id> --no-delegation
agentos cron list --json          # each job carries "delegation": true | false
```

The run is the job's agent (`--agent`): it loads that agent's `AGENTS.md`,
`SOUL.md` (a team role's persona), `IDENTITY.md`, `TOOLS.md` and
`HEARTBEAT.md`, cut to the same `bootstrap_max_chars` /
`bootstrap_total_max_chars` budget as any turn, and never `USER.md`,
`BOOTSTRAP.md` or private memory. `AGENTS.md`, `TOOLS.md` and `HEARTBEAT.md`
are read first and `SOUL.md` and `IDENTITY.md` take what is left of
`bootstrap_total_max_chars`, so a long persona is cut before the run's
instructions are. Its subagents run at that agent's
`subagents.max_concurrent_children`, so a team's coordinator runs its whole
team at once on a schedule as it does in a chat
([`agents.md`](agents.md#the-whole-team-at-once)).

What the job gains is `sessions_spawn` and `sessions_yield`, nothing else:

- **The run waits for its subagents.** A scheduled run is one-shot: once its
  turn ends the run is recorded and delivered, so a result cannot be pushed
  back to it later the way it is to a chat. In a cron turn `sessions_yield`
  (no `session_key`) therefore waits for the subagents that turn started and
  returns their results in the same turn; the agent then writes its final
  answer. The waiting turn holds no slot while it waits. A subagent the turn
  did not wait for is still collected: the run waits for it under the job's
  `--timeout` and appends its answer to the run's output.
- **So does every subagent under it.** A subagent of the run that starts
  subagents of its own is in the same position, at any depth: its
  `sessions_yield` waits and returns their results inside its turn. The run
  therefore gets each subagent's final answer, not an interim "I asked
  someone, I will report back".
- **A subagent that did not succeed fails the run.** If any subagent the
  run's turn started failed, timed out or was cancelled, the run is recorded
  as failed and the error names each one and its status; what the run
  produced is still delivered after it. A subagent the run (or a subagent
  under it) stopped on purpose counts as failed too. Subagent answers copied
  into the output carry an untrusted-data notice and are cut to a share of at
  most 4,000 characters each (the full answer stays in the subagent's session).
  A subagent whose session is never marked finished, with nothing running
  it, is given up on after 10 seconds and counted as failed, rather than
  holding the run to its timeout.
- **The run ends what it started.** Subagents still running when the job's
  timeout is reached are stopped and the run fails; a cancelled run stops
  them too. Once the run's output is settled, anything still running under
  its subagents is stopped as well. They are stopped the way aborting a run
  stops its children: deepest first, with the approval prompts they were
  waiting on withdrawn. The run asks for the stop and does not wait for each
  subagent to unwind before it is recorded. Only the run's own subagents are
  touched: a job bound to a session other turns use leaves their subagents
  alone. Set `--timeout` to cover the whole delegated job, not only the
  coordinator's own turn (the default is 600 seconds).
- **Nothing under the run is ever woken.** A subagent's completion is
  recorded on its parent's session but starts no turn there, whether that
  parent is the run's session or a subagent under it, including after a
  gateway restart: a run a restart cut short is not resumed, and its
  subagents are closed out as abandoned.
- **A subagent never gets more than the job.** Each child is clipped to the
  cron turn's own tool surface and permission mode. A job with no mode gives
  its children no shell or file writes. A job with a mode (`--mode`)
  passes it on while the run lasts: a child runs commands and writes outside
  its own workspace as the job's own turn does, never above `auto`, what the
  mode asks about reaches you through the approval queue, and the child loses
  the mode when the run ends. The
  child also keeps the
  run's sandbox, workspace lockdown and write-deny globs (the job's
  `workspace_write_deny_globs` included), on top of its own agent's: a child
  of another agent never runs unsandboxed or writes a path the job may not,
  even if that agent has no such settings. See
  [`tools-and-sandbox.md`](tools-and-sandbox.md#delegated-work-and-caller-authority).
- **Other agents must be listed.** A cron turn may start a subagent of its own
  agent. Reaching another agent needs that agent in the job agent's
  `subagents.allow_agents`, and `[session_access]` still applies; see
  [`agents.md`](agents.md#delegation-mode) and
  [`sessions.md`](sessions.md#session-access).
- **Still withheld:** `sessions_send`, `subagents`, `acp`, `cron`, `message`
  and private memory, exactly as for any cron turn. No coding harness either:
  `sessions_spawn(runtime="acp")` is refused in the run and in every subagent
  under it, unless you gave the job a
  [coding-harness grant](#let-a-job-drive-a-coding-harness).

Only you, the gateway owner, may switch delegation on, and only for
`agent_turn` jobs. A mode (`--mode`, or the older `--elevated`, `--elevated-mode`), scripts
(`--script`, or a `script` job) and the coding-harness grant (`--acp`) follow
the same rule:

- the in-agent `cron` tool takes them only from the owner's own CLI or Web
  session, and delegation (plus a capped mode, never a script) from
  [your own direct message](#schedule-a-team-job-from-your-own-direct-message).
  A turn someone else queued on that session (a channel sender's
  `sessions_send`) is not the owner, even though it runs there. A job the
  tool creates or edits for anyone else never delegates, and a chat cannot
  edit or clone a delegating job;
- `cron.add` / `cron.update` refuse a connection bound to an agent with
  `cron.operator_required`: an agent's shell running
  `agentos cron add --delegation`, and a connection that proves no owner
  secret (a web console that has not been unlocked). The same connection may
  still create and edit plain jobs, and pause a job that has one of these
  grants, but not change or resume it.

Running a job is not a grant: an agent may still start an existing
delegating, elevated or script job early with `cron.run` (`agentos cron run`),
because you authorised the job when you gave it the grant.

An `alsoAllow` list cannot stand in for the flag. In the in-agent tool and the
RPC API the same switch is `tool_policy.delegation` / `delegation`.

### Let a job drive a coding harness

A scheduled run cannot start an ACP coding harness (Claude Code, Codex, Gemini
CLI, ...; see [`acp-agents.md`](acp-agents.md)): a harness is an agent CLI with
its own shell and file tools on your machine, outside the job's tool surface.
To have a job do periodic development work (a nightly fix, a dependency bump,
test triage), grant it the harnesses it may use:

```sh
agentos cron add --cron "0 3 * * *" --job-kind agent_turn --name nightly-fix \
  --acp codex --acp-mode approve-all --timeout 3600 \
  --text "Have Codex fix the failing test in ~/Code/my-app and report what it changed."
agentos cron update <job-id> --acp codex,claude      # replace the grant (mode: approve-all)
agentos cron update <job-id> --no-acp                # remove it
```

- **Only the harnesses you name.** `--acp` takes harness ids (`agentos acp
  list`), comma-separated; `*` is not accepted. The job's turn gets
  `sessions_spawn` and `sessions_yield`, and `sessions_spawn(runtime="acp")`
  starts a named harness; any other id is refused (`ACP_AGENT_NOT_GRANTED`).
  Without `--delegation` that is all `sessions_spawn` does in the job. With
  `--delegation` the job's subagents may use the grant too. A job without the
  grant is refused as before.
- **A fixed permission mode.** `--acp-mode` is `approve-all` (the default
  for a new grant; `cron update --acp <ids>` without it keeps the job's mode:
  edits and commands run with nobody asked, which is what development work
  needs; the harness starts in a worktree or a directory you set aside, see
  below), `approve-reads` (the harness reads freely, every edit and command is
  rejected; a run whose edits were all rejected still reports success) or
  `deny-all`. A grant given from your own direct message while it runs at `ask`
  (`permissions.mode = "ask"`, or an older `owner_dm_mode = "on"`) defaults to `approve-reads` instead, the most that
  direct message may give. `ask` is not accepted, because nobody answers a scheduled run:
  what the mode does not approve is rejected and the harness carries on. The
  mode is the job's own, so the gateway-wide default `[acp] permission_mode`
  does not apply to it, but your stops do: a gateway-wide `deny-all` wins, and
  so does a stricter `[acp] agent_permission_modes` entry for the job's agent,
  read again at every harness turn. The turn may ask for a stricter mode,
  never a looser one, and a `harness_mode` that stops the harness asking
  (`bypassPermissions`, `full-access`, `yolo`) is accepted only when the
  effective mode is `approve-all`.
- **A worktree, or a directory you set aside.** The harness must be started
  with `worktree=true` (a fresh managed git worktree of the repository at
  `cwd`) or with a `cwd` under `[acp] allowed_cwds`; anything else is refused
  (`ACP_WORKTREE_REQUIRED`). A job that runs as a team member
  (`--agent coordinator`), whose own workspace is a role folder and no git
  checkout, may take a worktree of the main agent's workspace: `worktree=true`
  with `cwd` omitted or naming it. This sets where the harness starts. It does not
  contain it: an `approve-all` harness has your shell and can reach any path
  your user can. A worktree a run created stays under
  `<state>/acp/worktrees/` on its own branch (`acp-<id>`) for you to review
  or merge; nothing removes it for you.
- **Part of the run.** The harness's answer comes back inside the run
  (`sessions_yield` waits for it), marked untrusted and clamped like a
  subagent's. A harness the turn did not wait for is collected before the run
  is recorded; one that failed fails the run. The job's `--timeout`, a cancel
  and the end of the run stop every harness session the run started, and
  nothing wakes a session afterwards. A harness session is `oneshot`
  (`mode="persistent"` is refused) and cannot be continued by a later run. Size
  `--timeout` for the whole job (the default is 600 seconds).
- **Live only while the run is.** The grant is opened when the run starts and
  closed when it ends. After that nothing can start or continue a harness
  under it, and a turn someone later sends to one of its harness sessions runs
  under the gateway's ordinary rules.
- **Still checked.** `[acp] enabled` and `allowed_agents`, `max_concurrent`,
  the `cwd` rules, and the confinement refusals: a job whose turn runs under
  the sandbox (give the job a mode too when the sandbox is on), workspace
  lockdown or write-deny globs cannot start a harness. The grant stands in
  only for the shell and file tools a job with no mode lacks.

### A dev job, and what a job cannot do

A job that codes needs all three grants: a shell (a mode: `--mode`, or the older `--elevated`), subagents
(`--delegation`) and a harness (`--acp`). `--dev` gives them in one flag:

```sh
agentos cron add --cron "0 3 * * *" --job-kind agent_turn --name nightly-dev --dev \
  --timeout 3600 --text "Run the tests in the project; have a harness fix what fails."
agentos cron update <job-id> --dev                   # the same, on an existing job
agentos cron add ... --dev --acp codex               # name the harnesses yourself
agentos cron add ... --dev --no-delegation           # withhold one of the three
```

`--dev` is `--elevated` (`--mode auto`), `--delegation` and `--acp` for every
harness installed on the gateway (`agentos acp list`: allowed, on `PATH`,
with its adapter present, an `[acp.agents.<id>]` command that resolves, or
`npx` on `PATH` to fetch the adapter of a harness whose own CLI is installed;
a harness `npx` would download whole on first use is not counted)
with `approve-all`. A grant named beside it is left as you gave it. With no
harness installed the job gets the first two and the result says the third is
missing. It is the same three owner-only grants: refused from an agent's
shell, and each is checked as if given alone. In chat the `cron` tool takes
`tool_policy: {"dev": true}`.

A job without a grant still runs and reports success; it just never has the
tool. So `cron add`, `cron update` and `cron status` say what an `agent_turn`
job cannot do with the grants it has, and how to add it:

```text
This job runs with what it was granted, and reports success either way:
  - no shell and no file writes (exec_command, write_file, edit_file); add --elevated
  - cannot start subagents (sessions_spawn); add --delegation
  - cannot start coding harnesses (sessions_spawn runtime='acp'); add --acp <harness ids>
  `agentos cron update <id> --dev` grants all three (a shell, subagents and the installed coding harnesses).
```

`--json` carries the same as `missingGrants` (`[{grant, lacks, fix}]`, empty
for a job with all three and for the other job kinds); the `cron` tool's add
result and `get` carry `missing_grants`.

**What you are accepting.** With `approve-all`, every time the job fires an
LLM decides what a coding agent with your shell does, with nobody asked.
Anything the job or the harness reads (a web page, an issue, a README) is
untrusted input one step away from that shell. Use it for a job scoped to one
repository and one narrow task, and prefer `approve-reads` for jobs that only
review or report.

The grant is yours alone, like `--delegation`: your console, the CLI from your
own terminal, or your own direct message (below) may set, change or remove
it; `cron list` shows it in a `Harnesses` column, `cron status` and
`cron list --json` as `acp`. In the RPC API it is `acp` (or `toolPolicy.acp`):
`{"agents": ["codex"], "permission_mode": "approve-all", "worktree": true}`;
`"acp": false` removes it. An agent's connection, an unbound connection, a
channel stranger or group, an OpenAI-compatible API turn and the job's own run
cannot set or widen it, and cannot edit, clone, run from chat or remove a job
that has it. From your own direct message the in-agent `cron` tool takes
`tool_policy.acp` for a job created there, in a mode that direct message could
run unattended itself: `approve-reads` or `deny-all` while it runs at `ask`
(`permissions.mode = "ask"`, or an older `owner_dm_mode = "on"`), `approve-all`
only when it runs at `auto`; the grant is checked against that mode again at
every run.

`agentos acp run` is not a way around this: it refuses to run inside an agent
session (an agent's shell, a job's script, another harness).

### Schedule a team job from your own direct message

"Every morning at 8:00 the CMO plans content and assigns it to the team", sent
from your phone to your main assistant, becomes a job like the one
`agentos cron add --agent cmo --delegation` makes, when the message is
[your own direct message](approvals-and-permissions.md#your-own-direct-message)
(not turned off by an older `permissions.owner_dm_mode = "off"`). The in-agent `cron` tool then accepts:

- `tool_policy.delegation: true`, as above;
- `agent_id`, to run the job as another configured agent (`main` or an enabled
  `[[agents]]` entry; anything else is refused and the error lists the real
  ones). Such a job always uses `session_target=isolated`. The same `agent_id`
  lists, reads, edits, runs or removes that agent's jobs;
- `tool_policy.elevated: "bypass"` (the stored word for mode `auto`), only when
  your direct message itself runs at `auto`: `permissions.mode` is `auto` (the
  default) or `bypass`, or an older config says `owner_dm_mode = "bypass"` with
  a `default_mode` of `bypass` or `full`. `"full"` (mode `bypass`) is never
  accepted from a chat.

The result is delivered back to the direct message the job was created from.
The tool's answer to `add` names the agent (`agent_id`) and whether the job may
delegate (`delegation`), so the reply in your chat can say both.

The job is marked as created from your direct message (`tool_policy.requester =
"owner_dm"`; the tool's `get` shows `"from_your_dm": true`) and that mark only
ever lowers it. AgentOS writes the mark; a `tool_policy.requester` passed to the
tool is refused from a chat (and dropped from the console), so no job can be
claimed as created from your direct message after the fact. A clone is marked
again only when your direct message makes it. Every run is capped again with the settings in force then: if
you later set `permissions.mode = "ask"` (or `owner_dm_mode = "on"` or `"off"`), or turn the sandbox on, the job
runs with no mode and so without a shell. A warned command in it is refused
(the run is unattended, so there is nobody to ask) and the refusal is part of the
run's output in your direct message; it is never run silently, and no approval
is left waiting. Subagents of the job are clipped to it as for any delegating job.

What stays the console's:

- scripts (`job_kind: "script"` or a pre-run `script`);
- `delivery.mode = "channel"`, `target_session_key`, `profile` / `allow` lists;
- giving delegation or a mode to a job that was not created from your direct
  message, and running, editing, cloning or removing a delegating job, or one
  with a mode, created on the console;
- running a console `agent_turn` job that would run above what your direct
  message may do unattended. This check counts a job with no elevation of its
  own as running at `cron_default_mode` (`bypass` by default), although its run
  gets no shell, so while your direct message runs at `ask` it is run from the console. A job pinned to `elevated: "off"`, a reminder or a
  system event can be run from your direct message;
- a turn your direct message only queued, woke or spawned: a `sessions_send`
  to a console session and anything that turn queues in turn keeps the chat
  rules, however many hops on. So does everyone else's chat, a group message
  from you, and an agent's own turn; none of them may name another agent.

From your own console (`agentos cron update --mode` / `--elevated` / `--delegation` /
`--tool-policy`, or the same switches in the Web UI), giving such a job a grant
makes it a console job: the mark is dropped and the cap no longer applies. Only
an edit that raises a grant does that (elevation above the job's current
effective value, where no `elevated` counts as `cron_default_mode`, or delegation
turned on); renaming the job, changing its schedule, or replacing its tool policy
with one that grants no more keeps the mark and the cap. An agent's connection
(its shell, or any connection that proves no owner secret) never lifts the cap,
and it cannot clear the job's explicit `elevated` either: that is refused with
`cron.operator_required` for every job, from your direct message or not.

### Jobs a team you started schedules

A subagent has the `cron` tool when you started its chain yourself: at the
console (Web, desktop or CLI) or in
[your own direct message](approvals-and-permissions.md#your-own-direct-message),
at any depth (your subagent's own subagent, a coordinator's specialist). So a
coordinator can set up the team's nightly job, check it, run it and remove it
without you doing each step from the console. Who started the chain is recorded
by the gateway at every spawn (the root [ACP harnesses](acp-agents.md#subagents-and-teams)
use); nothing a model writes is read. Every other subagent keeps the tool
denied: a chain a channel stranger or group, a scheduled job, an
OpenAI-compatible API request or an agent's own connection started, a turn
anyone else queued on one of your subagents, and every subagent after a gateway
restart.

What such a subagent may give a job is what the turn that started the chain
could give:

| Chain started | `delegation` | `elevated` | `acp` (coding-harness grant) |
| --- | --- | --- | --- |
| at your console | yes | `"bypass"` (mode `auto`); `"full"` (mode `bypass`) is set from the console | any mode but `ask` |
| in your own direct message | yes | `"bypass"` (mode `auto`), only when that direct message runs at `auto` | the modes that direct message may give (`approve-all` only at `auto`) |

- A subagent that could not use a shell itself gives neither `elevated` nor
  `acp`: one whose tool policy withholds `exec_command` or `write_file`, or
  that runs sandboxed, workspace-locked or under write-deny globs. Whatever
  tool the subagent lacks is denied to its job as well. In a chain your direct
  message started it does not change a job that keeps either grant (an edit
  from a console chain drops both from the job instead), and in either chain
  it does not run one.
- The job records who asked: `created_from` is the subagent's session, and
  `list` / `get` / `add` show `requested_by_agent`. A job from a chain your
  direct message started is marked `from_your_dm` and capped at every run, as
  [above](#schedule-a-team-job-from-your-own-direct-message).
- A subagent reads every job of its agent (`list`, `get`) and changes, runs,
  removes, clones or reads the run history of the ones its chain created: jobs
  a subagent of the same agent created, and jobs a session it started created
  (a coordinator manages the job its specialist just made). Anything else is
  refused and says so. A job you later changed from the console in a way no
  subagent could (raised to `elevated: "full"`, or pointed at a channel or a
  webhook) is yours alone from then on: a subagent still reads it, and its
  change, run, removal, clone and run history are refused.
- `agent_id` (another agent's jobs, or a new job for it) is accepted only for
  an agent the subagent may delegate to: `subagents.allow_agents` and
  `[session_access]`, the rule `sessions_spawn` applies.
- Its jobs run in an isolated session. `session_target` `current` / `session` /
  `main`, `target_session_key`, scripts, `delivery.mode = "channel"`, `profile`
  / `allow` lists and `tool_policy.requester` stay your own turn's to set.
- Where the job reports: to your direct message when the chain started there,
  nowhere when it started at the console (the result is in the job's run
  history: `agentos cron runs <id>`, or `cron(action="runs")`).

A job a subagent creates with `acp` in `approve-all`, or with `elevated`, runs a
coding harness with nobody asked, or a shell at mode `auto`, where the same subagent's own
harness would ask you before each edit. That is the grant your console turn
could already give; a stricter `[acp] agent_permission_modes` entry for the
job's agent, or a gateway-wide `deny-all`, still wins at every run.

### Tools beyond the cron baseline

The cron surface is a fixed allowlist (read and search tools including `read_spreadsheet`, `web_search`,
`web_fetch`, `x_search`, the skill tools, plus `exec_command`, `write_file`
and `edit_file` when the job is elevated). A job that needs something else,
such as an MCP server's tools or `browser`, gets it from the operator's tool
policy for the agent the job runs as:

```toml
[[agents]]
id = "marketing"
[agents.tools]
also_allow = ["mcp_create_draft", "mcp_list_drafts", "browser"]
```

`also_allow` takes tool names or globs (`mcp_*`). It cannot add the tools a
cron turn is denied outright (`cron`, `message`, `sessions_send`, and
`sessions_spawn` without `--delegation`), and private memory stays unreadable
whatever it lists.

## Choose the Session Target

The default target is an isolated session. For most scheduled work, that is the
least surprising option.

Useful targets:

| Target | Use when |
| --- | --- |
| `isolated` | Each scheduled run should stand alone. |
| `session` | You want to deliver into a specific session configured by the runtime surface. |
| `current` | The job should continue in the session that created it (requires a bound session). |
| `main` | You want a system event for the main session. |

Example:

```sh
agentos cron add \
  --every 30m \
  --session-target isolated \
  --text "Check for urgent channel updates" \
  --name urgent-update-check
```

## Delivery

Disable delivery:

```sh
agentos cron add \
  --every 1h \
  --text "Create a private summary" \
  --no-deliver \
  --name private-hourly-summary
```

Deliver through a webhook:

```sh
agentos cron add \
  --every 1h \
  --text "Post a compact status summary" \
  --webhook-url https://example.com/hooks/agentos \
  --webhook-token-env AGENTOS_WEBHOOK_TOKEN \
  --name webhook-status-summary
```

Prefer `--webhook-token-env` or `--webhook-token-file` over inline tokens so
secrets do not land in shell history.

### Naming a channel recipient

Channel delivery is configured from the Web UI, the RPC API, or the in-agent
`cron` tool (below), and its
**Recipient** is the id the *provider* uses — a Telegram chat id
(`1245463966`, negative for a group) or `@username`, a Slack channel id. It is
not an AgentOS session key: `agent:main:telegram:direct:1245463966` names a
conversation inside AgentOS, and Telegram answers `chat not found` for it.

Both are visible in the UI and the two are easy to confuse, so a save that
carries a session key is rejected outright, and the gateway asks the channel
whether the chat exists before storing it. Where the recipients are known —
Telegram, whose pairing store lists every chat the bot may talk to — the Web UI
offers them as a dropdown, with an `Enter manually…` escape hatch for a group
chat that is not in `group_chat_ids`.

### Asking the agent for a specific destination

The in-agent `cron` tool takes an optional `delivery` object, so a job created
in conversation can announce somewhere other than the chat it was asked for:

```json
{
  "mode": "channel",
  "channel_name": "telegram",
  "channel_id": "-1001234567890",
  "best_effort": false
}
```

`delivery` is accepted on `add` and on `update`, so an existing job can be moved
without being re-created. `mode` is `origin` (the calling conversation —
identical to omitting `delivery` on `add`), `channel`, or `none`. `channel_id` follows the same recipient
rules as above and is validated when the job is saved, so a session key or a
non-numeric Telegram target fails immediately rather than at the next fire; an
empty `channel_id` uses the channel's configured default chat. `channel_name`
is checked against the configured channels, so a typo cannot be saved — note
that it is the entry's *name*, which is the adapter type unless the operator
renamed it. A destination field paired with `mode='origin'` or `mode='none'` is
rejected rather than quietly falling back to the caller. `best_effort` applies
to any mode.

Unlike the Web UI, the tool does not probe the adapter to confirm the chat
exists, and `account_id` is accepted and binds the job to a specific account
instance in multi-account setups. Webhook delivery and failure destinations
are refused outright here —
they stay CLI/Web/RPC-only, so an agent cannot be talked into POSTing job
output at an arbitrary URL.

`mode='channel'` needs an interactive CLI or Web caller and a `sessionTarget`
other than `main`. Asked from a chat channel it is refused and the job keeps
delivering to that same conversation, so a participant in one room cannot aim
scheduled output at another. Note that this gate is the same strength as the
one on `--mode` / `--elevated` and script jobs: `callerKind` says the request entered
through the gateway, not that a human approved it. Inside a Web or CLI session
the agent can set it without a confirmation step, so untrusted content the
agent reads can in principle steer the destination — the `delivery` block
echoed in the `add` response is there to be checked.

## Inspect and Run Jobs

```sh
agentos cron status <job-id>
agentos cron runs <job-id>
agentos cron runs <job-id> --limit 50
```

Run a job immediately:

```sh
agentos cron run <job-id> --yes
```

`cron runs` shows each run's `Output` (the reply, or a script job's stdout) and
`Delivery` (where that output went). Use `--json` for untruncated output.

### Asking the agent what a job did

The in-agent `cron` tool reads the same history through `action="runs"`, so you
can ask in chat — "what did the memory watchdog report today?" — and the model
answers from the recorded runs instead of guessing what the schedule produced:

```json
{"action": "runs", "job_id": "<job-id>", "limit": 5}
```

It returns each run's `started_at`, `success`, `output`, and `delivery`, plus
`error` on a failure. `limit` defaults to 5 and is clamped to 20, and output
longer than 2000 characters comes back with `output_truncated: true` — the full
text is always available from `agentos cron runs <job-id> --json`. The action is
scoped to the caller's own profile, the same boundary `remove` and `run` use.

A script job's stdout can contain whatever the script fetched (an RSS item, an
API response), and `action="runs"` puts that text in the model's context. That
is the same content a delivered job already mirrors into the chat, but a job
that reports nowhere is now readable too, so treat script output as untrusted
input the same way you would any fetched content.

## Update or Remove Jobs

```sh
agentos cron update <job-id> --enabled
agentos cron update <job-id> --disabled
agentos cron update <job-id> --every 2h
agentos cron remove <job-id> --yes
```

Primary delivery destinations are not patched in place from the CLI. Remove and
re-add a job when the primary channel or webhook destination needs to change.

### Editing and cloning a job from chat

The in-agent `cron` tool edits jobs the same way, so "change that reminder to
7:30" does not have to become a delete-and-recreate — which would reset the
job's kind, timezone, tool policy, and delivery target to defaults:

```json
{"action": "get",    "job_id": "<job-id>"}
{"action": "update", "job_id": "<job-id>", "task": "Summarize yesterday's PRs"}
{"action": "update", "job_id": "<job-id>", "schedule": {"kind": "cron", "expr": "30 7 * * 1-5"}}
{"action": "update", "job_id": "<job-id>", "enabled": false}
```

`action="get"` returns the full record — kind, timezone, schedule, session
target, delivery, tool policy, wake mode, timeout, script fields — which
`action="list"` does not. `action="update"` patches only the keys it is given
and keeps the job's id and everything else.

Deriving a second job from an existing one is `clone_from` on `add`. The clone
inherits every setting of the source and overrides only what is passed
alongside; the source keeps running:

```json
{"action": "add", "clone_from": "<job-id>", "task": "Summarize yesterday's incidents"}
```

Delivery is one of the settings a clone inherits, so a clone announces wherever
its source did unless it is given a `delivery` of its own — passing one
redirects the clone and leaves the source alone. To move the existing job rather
than derive a second one, pass `delivery` to `update`:

```json
{"action": "update", "job_id": "<job-id>",
 "delivery": {"mode": "channel", "channel_name": "telegram", "channel_id": "-1001234567890"}}
```

A repoint keeps the job's id, its run history, and its websocket topic, so
subscribers watching the job stay attached. The gates are the same ones `add`
applies: `mode='channel'` needs an interactive CLI or Web caller and a session
target other than `main`, the recipient is validated at save time, and a chat
caller cannot repoint a job that already answers somewhere that chat cannot
address. Webhook destinations and failure destinations remain CLI/Web/RPC-only.

Both paths keep the operator gates. A job carrying a script or
`tool_policy.elevated` can only be cloned or updated by an interactive CLI or
Web caller, and so can the task of an `agent_turn` job that is not pinned to
`elevated = "off"` (a job with no elevation of its own still gets no shell when
it runs; this check predates that); a chat's edit of its own job keeps it at
`elevated = "off"`. So can a job whose delivery points somewhere the calling session
cannot post — another channel, or a webhook — because rewriting its text or
cloning it would put the caller's words on somebody else's destination. A
webhook's URL and token are never disclosed by `action="get"`: it reports the
host plus `webhook_url_set` / `webhook_token_set`. Cloning a one-shot `at` job
requires an explicit new schedule, and a clone always starts enabled.

## Overlapping Runs

A job's next run can come due while its previous run is still going — a long
agent turn on a short interval, or a run that hangs until its timeout.
`--concurrency` decides what happens then:

| Policy | When the next run comes due during a run |
|---|---|
| `forbid` (default) | Skip it. The next run is scheduled from when the running one finishes. |
| `replace` | Cancel the running run and start the new one. The cancelled run is kept in `cron runs` as `replaced by a newer run`; it is not counted as a failure. |
| `allow` | Start the new run alongside. The newest run owns the job's schedule and counters; the earlier one is kept in run history only. Runs still count against the scheduler's concurrent-run limit. |

```sh
agentos cron add --every 5m --job-kind agent_turn \
  --text "Check the deploy queue" --concurrency replace
agentos cron update <job-id> --concurrency allow
```

`replace` can only cancel a run the scheduler itself started; a run started by
`agentos cron run` is left to finish, but its result no longer updates the job.
One-shot `--at` jobs have no next run, so the policy never applies to them.

## Job Health

`agentos cron list --json` (the `cron.list` RPC) and `cron status` report each
job's `concurrency` and a `health` block:

```json
"health": {"consecutive_failures": 3, "last_error": "Timeout after 600.0s", "degraded": true}
```

`consecutive_failures` is the job's current failure streak; one successful run
resets it to 0. `last_error` is the error of the most recent finished run and
is `null` after a success — a run in progress does not clear it, so a degraded
job keeps showing why. `degraded` turns on at 3 consecutive failures. A recurring
job is marked `failed` and stops after 5, and an authentication-class error
(401/403, invalid key) disables it on the first failure.

A WebSocket client subscribed to a job (`cron:<id>`, or `cron:*`) gets
`cron.run.finished` once the run is on record: the run's history entry and the
job's new `health` are already saved, so a re-read agrees with it. The event
carries `runId`, `status` (`ok`/`error`), `error`, `durationMs`, the job's
`health`, `lastStatus`, `nextRun`, and the job as `cron.list` renders it
(`job`), so no re-read is needed. For a one-shot job its run deleted,
`jobDeleted` is true and `health` is `null`.

## Sleep, Restarts, and Clock Changes

The scheduler plans its next wake against both the wall clock and the system's
monotonic clock and wakes at whichever says the time has come first, re-checking
at least once a minute. Whether a job is due is always decided by the wall
clock, because schedules are wall-clock times.

- **Laptop sleep.** The monotonic clock stops while the machine sleeps. On the
  first wake after the lid opens the scheduler sees that the wall clock moved
  on and runs every job that came due in the meantime — once each, however many
  runs were missed (a five-minute job asleep for an hour runs once, not twelve
  times). The gateway also notices the thaw on its own maintenance tick and
  wakes the scheduler at once.
- **Clock set back** (an NTP correction, a manual change). Nothing fires early
  and nothing fires twice: a run's next slot is always computed after the moment
  that run started, so a job never repeats the slot it just ran.
- **Gateway restart.** Jobs missed while the gateway was down are caught up at
  boot: at most 5, staggered over 10 seconds; any further missed recurring jobs
  skip ahead to their next slot. Missed *agent* jobs (an agent turn, or a main
  session system event) wait 2 minutes after boot so they do not compete with
  channel start-up for the model; reminders and script jobs run straight away.
  The wait shows as the job's next run time, so `agentos cron list` is accurate
  meanwhile, and a crash during the wait does not lose the job.

Change the post-boot wait for agent jobs (seconds; `0` runs them at boot like
every other job), then restart the gateway:

```sh
agentos config set scheduler.startup_agent_delay_seconds 300
```

```toml
[scheduler]
startup_agent_delay_seconds = 300
```

The gateway log records `scheduler_wake_gap` (a sleep or a clock moved
forward), `scheduler_clock_back`, and `scheduler_late_wake` (the scheduler woke
more than twice as late as planned) when they happen.

- **Safe mode.** A gateway that crashed three times in five minutes boots in
  safe mode and does not start the scheduler: no job runs on its own until
  safe mode clears (after five quiet minutes, or `agentos channels start
  --yes`), and the startup catch-up runs then. `agentos cron run <id>` still
  works meanwhile, except for a job the crash left marked running. See
  [Gateway](gateway.md#crash-loop-breaker-safe-mode).

## Automation From Outside

Something outside AgentOS — CI, a repository webhook, a no-code workflow — can
start agent work without a chat channel through the inbound webhooks:

```sh
curl -X POST -H "Authorization: Bearer $AGENTOS_HOOKS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message": "Nightly build failed: summarize the log", "idempotency_key": "build-4211"}' \
  http://127.0.0.1:18791/api/v1/hooks/agent
```

- `/api/v1/hooks/agent` enqueues the message into `agent:main:hook:agent`
  (or another `agent:<agent>:hook:...` key you pass as `session_key`).
- `/api/v1/hooks/wake` asks the heartbeat loop to run its next tick now
  (a disabled heartbeat or quiet hours still skip it).
- `/api/v1/hooks/<name>` maps any JSON body to an agent, a session and a
  message template set in `[hooks.routes.<name>]` — point a repository's
  webhook straight at it.

They use their own `[hooks] token`, never the gateway token. Retried
deliveries are deduplicated by `idempotency_key` (or the `Idempotency-Key`
header) for five minutes; each hook is limited to `rate_limit_per_minute` calls
and `max_sessions_per_hook` sessions per hour; reusing an idempotency key for a
different body is `409`. Setup: [Configuration → Inbound
webhooks](configuration.md#inbound-webhooks); responses: [HTTP API → Inbound
webhooks](http-api.md#inbound-webhooks).

## Troubleshooting

Check the gateway and job state:

```sh
agentos gateway status
agentos cron list
agentos cron status <job-id>
agentos cron runs <job-id>
```

If a job posts to a channel, also check:

```sh
agentos channels status
```

A `script` job that appears to do nothing is usually working as designed: empty
stdout, or a final `{"wakeAgent": false}` line, means silence.
`agentos cron runs <job-id>` distinguishes the two — a silent run is recorded
with a `silent: …` summary (followed by whatever the script printed above its
gate, which `agentos cron output <job-id>` shows in full), while a broken script
is recorded as a failure with the exit code and stderr.

Read next:

- [`channels.md`](channels.md)
- [`operations.md`](operations.md)
- [`troubleshooting.md`](troubleshooting.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
