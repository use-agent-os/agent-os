# Approvals and Permissions

Approvals and permissions control how AgentOS tools are allowed to act.
They matter most when an agent can write files, run shell commands, publish
artifacts, post into channels, or call external services.

Use this page before running unattended automation or giving a channel-connected
agent broad tool access.

AgentOS has one owner: you. There are no separate kinds of user; it only
tells apart requests that came from you directly (your own chat, the console or
desktop app you unlocked, your terminal, or a direct message from a sender you listed
in a channel's `setup_approvers`) from input that did not: other agents and
subagents, scheduled jobs, other members of a group chat, and content the agent read
(web pages, files, emails). That input could be steered by someone else (prompt
injection), so a change it asks for waits for your approval.

## Permission Profiles

Single-shot automation accepts an explicit permission profile:

```sh
agentos agent --permissions restricted -m "Inspect this repo"
agentos agent --permissions on -m "Run with host execution and approvals"
agentos agent --permissions bypass -m "Trusted local automation"
agentos agent --permissions full -m "Fully trusted local automation"
```

Practical meaning:

| Profile | Use when |
| --- | --- |
| `restricted` / `off` | The task should stay conservative and avoid elevated execution. |
| `on` | Host execution is allowed, but approval checks still matter. |
| `bypass` | You trust the task enough to auto-grant approvals while keeping sensitive-path checks. |
| `full` | You fully trust the task and environment. Use sparingly. |

For automation, prefer the narrowest profile that can complete the task.

These profiles apply to interactive CLI and Web turns. A cron job of kind `agent_turn`
(unattended automation) gets no shell and no file writes unless you give that job elevation with
`--elevated` or `--elevated-mode {bypass,full}` when you create or update it;
`permissions.cron_default_mode` does not change that. Other job kinds (like reminders and script
runs) are never elevated.
See [`cli.md`](cli.md#letting-a-cron-job-run-shell-based-skills) for details and security
implications. Starting subagents from a cron job is a separate, per-job opt-in (`--delegation`,
off by default) that never raises the tools or elevation the job or its subagents get; see
[`scheduling.md`](scheduling.md#delegate-to-subagents).

### Subagents and teams

A subagent has no elevation of its own. It runs at the elevation of the turn
that started its chain, when that turn was yours:

| Chain started by | A subagent's warned command (`rm`, `pip install`) or write outside its own workspace |
| --- | --- |
| You at the console, the desktop app or the CLI (default `bypass`) | Runs, as it does for the agent you are talking to. `apply_patch` also accepts files in that agent's workspace (your project). |
| You in your own direct message, `owner_dm_mode = "on"` | Asks you: the request is in the approval queue and in that DM with **Approve** / **Deny**, naming the subagent's session, and the subagent waits for the answer. |
| You in your own direct message, `owner_dm_mode = "bypass"` | Runs. |
| A scheduled job you gave `--elevated` | Runs, while that run lasts. |
| A channel stranger or group, an OpenAI-compatible API request, a connection the gateway knows is an agent's, a scheduled job without `--elevated`, anything after a gateway restart | Refused: "requires human approval, but this run is unattended", as before. |

This holds at any depth (coordinator → specialist), and a subagent never gets
more than the turn above it had: `full` is passed on as `bypass`, so the
sensitive-path block always applies to a subagent, and a turn that ran under
the sandbox, workspace lockdown or write-deny globs passes those on unchanged.
Who started the chain is recorded by the gateway at each spawn, never read from
what a model writes; a turn someone else queues on one of your subagents does
not count as yours. A command that signs with a wallet key is never asked on a
subagent's behalf.

A child that was refused a tool call still ends its turn, so its completion
says so: the parent reads `refused_tools=<tool> (<reason>)` beside the child's
status and passes it up, and the Session tab marks the row.

## Your Own Direct Message

A direct message you send the bot on Telegram, Slack or Discord counts as you,
the way your console does, when the channel entry lists your user id in
`setup_approvers` (see [`channels.md`](channels.md#your-own-direct-message)).
`permissions.owner_dm_mode` decides how much it may do:

```toml
[permissions]
owner_dm_mode = "on"   # "on" (default) | "bypass" | "off"
```

| `owner_dm_mode` | A warned command (`rm`, `pip install`, a write outside the workspace) |
| --- | --- |
| `on` (default) | asks: the chat gets the prompt with **Approve** / **Deny** buttons while the command waits, and the same reply carries on once you press |
| `bypass` | runs without asking; the sensitive-path floor still applies |
| `off` | fails with "requires human approval, but this run is unattended", as in anyone else's chat |

Only your own direct message gets Approve / Deny buttons. In anyone else's chat a
tool that needs approval (`exec_command`, `write_file`, `apply_patch` outside the
workspace, `env_set`) fails instead of asking, and no buttons are sent.

The command waits a few minutes for your press.
**Approve** runs it and **Deny** refuses it, and the agent's reply goes on from there;
the press starts no new message of its own. A press after the wait has run out is
passed on as your next message ("Approve" / "Deny"), so the agent can try again. A
press counts only in the chat the prompt was sent to: the same button pressed
anywhere else is refused.

Your direct message never runs above your console: the elevation is capped at
`permissions.default_mode`, so with `agentos sandbox on` (`default_mode = "off"`)
it runs sandboxed like the console does (so it cannot start a coding agent, and
the work it starts stays sandboxed). `full` is not offered. A session `/elevated`
mode the console left on that chat's session never lifts it: it runs at exactly
the mode above, or at the one you set from the chat itself (below).

**Changing it from the chat.** In your own direct message you can change the
mode for that chat session, the way `/permissions` does in the terminal:

```text
/permissions            # or /permissions status: what this chat runs at now
/permissions bypass     # stop asking in this session
/permissions on         # ask again for each warned command
/permissions off        # clear the session's mode: owner_dm_mode applies again
```

`/elevated` is the same command. The same caps apply: `on` or `bypass` only
(`/permissions full` is refused in a chat), never above
`permissions.default_mode`, so with the sandbox on the chat still runs sandboxed
and the reply says the mode was capped. Each change also forgets the approvals
this session remembered. The mode lives in the gateway's memory for that one
session: `/new`, `/reset` (`/clear`), a reset of that session from the console
or the CLI, deleting the session or a restart clears it, and it is never written
to your config. A reset also takes **Allow for this session** off the prompts
from before it: a press on one of those grants nothing, and neither does a
second press on a prompt already answered; either way it says "This prompt is no
longer active." In any other chat (someone else's
direct message, a group, a channel, a thread) `/permissions` and `/elevated`
answer "/permissions works only in your own direct message with this bot" and
change nothing.

A prompt in your own direct message also has a third button, **Allow for this
session**, when your console default allows `bypass`. Pressing it approves the
command and sets that chat session to `bypass`, as `/permissions bypass` would:
the rest of the session does not ask, until `/permissions on`, `/new` or
`/reset`. A session at `bypass`, set either way, also gets [setup changes
applied at once](agents.md#applied-at-once), as with `owner_dm_mode = "bypass"`;
changes only the console may decide still wait. Only you can press it, in that
chat, on that prompt: a press from
anyone else, from another chat, or on a prompt that never showed the button (a
group's, a stranger's, a subagent's relayed prompt, a signing command) is
refused, even with the button's data copied. Groups keep **Approve** /
**Deny** for the requester and setup approvers, as before.

With the mode `on` or `bypass`, your own direct message also gets what only the
console had: `agents_list` and `subagents`, the [`session_access`](configuration.md#session-access-and-per-agent-skills)
exemptions, coding agents (ACP harnesses; their permission prompts arrive in the
same chat as buttons) and, with `bypass`, [setup changes applied at
once](agents.md#applied-at-once). Changes only the console may decide still wait
for the console.

**What counts as your own direct message.** All of these, judged when the
gateway admits the message, never from what the message says:

- a one-to-one chat the platform itself proves, with a person, and a direct
  session key:
  - Telegram: a new message (not an edit, not a channel post) in a private chat
    whose id is the sender's, from a user that is not a bot;
  - Slack: a `D` conversation of type `im` (a multi-person DM is never one), with
    the sender, and every workspace the event names, being the bot's own
    workspace (a Slack Connect user from another workspace is not you);
  - Discord: a channel outside any guild that Discord says is type 1 (a group DM
    is type 3; when the type is not known yet the gateway asks Discord once, and if
    that fails the message is not yours and that chat is not asked again for a
    minute), not from a bot or a webhook;
  - the app's native `/permissions` slash command on Slack or Discord: the same
    proof, and the conversation must be the bot's own DM with you, not a DM
    between you and someone else. On Slack the `D` conversation must be the one
    your messages to the bot came from, or the one `conversations.open` returns
    for you (asked once, then remembered; if it fails, it is not yours). On
    Discord the interaction context must be the bot's DM (a user-installed app's
    command in a DM between two people is not);

  a group, a channel, a thread or anything the adapter cannot prove is not;
- one sender: a debounce window that merged messages from two people is not
  anyone's own request, and a merged batch counts only if every message in it
  is proven one-to-one;
- that sender is listed in `setup_approvers` of **that** channel entry (a listing
  on another bot does not count) and the channel admitted them (paired, or in
  `allowed_user_ids`);
- a platform that names the sender itself: Telegram, Slack or Discord. An email
  `From` is whatever the message says, so email never counts;
- the turn is not work another turn started (it inherited no authority ceiling).

A turn the gateway queues on your direct-message session itself (a wake after a
subagent or background command, a goal continuation, a `sessions_send` from
another session) is never your own message: it runs as before, unattended.

**Work it starts.** A subagent, a `sessions_send` or a coding agent your direct
message starts records you as the requester, the same as console work: a turn it
sends to your console session is still yours. The ceiling of the turn that
started it still applies (tools, elevation, sandbox, workspace lockdown and
write-deny globs). A subagent runs at your direct message's elevation: under
`"on"` its warned commands ask you here with buttons, under `"bypass"` they run
(see [Subagents and teams](#subagents-and-teams)).

**Scheduled jobs.** From your direct message you can schedule a team job: one
that delegates to subagents and runs as another configured agent, delivered back
to your direct message (see
[Schedule a team job from your own direct message](scheduling.md#schedule-a-team-job-from-your-own-direct-message)).
Such a job runs unattended, with nobody to press Approve, so it never runs above
what your direct message may do without asking: with `owner_dm_mode = "on"` it is
not elevated at all (no shell, so a warned command is refused, never run), and
only with `"bypass"` (and a console default of `bypass` or `full`) may it be
elevated to `bypass`. The cap is checked again at every run. It follows
`owner_dm_mode`, not the chat session's own mode: `/permissions bypass` or
**Allow for this session** neither lets you elevate a job nor raises one already
scheduled. Scripts stay
console-only. Only the turn you start in your direct message gets this: a console
turn your direct message queued, and anything that turn queues in turn, is still
recorded as started from your direct message and keeps the chat rules (not
elevated, no scripts, no delegation, no other agent), however many hops on. For
the same reason the chat cannot run, edit or remove a script, elevated or
delegating job created on the console, nor run a console job that would run above
its own reach (that check counts a plain console job as running at
`cron_default_mode`, although its run gets no shell); do that from the console.

**Who can change it.** `setup_approvers` and `permissions.owner_dm_mode` are
yours alone: an agent's config write, or a console that has not proved it is
you, is refused both. To keep a listed approver's direct message as it was
before, set `owner_dm_mode = "off"`.

## Workspace Containment

Set a workspace for file and shell work:

```sh
agentos agent \
  --workspace /path/to/project \
  --workspace-strict \
  -m "Summarize this repo"
```

Contain writes to the workspace or scratch directory:

```sh
agentos agent \
  --workspace /path/to/project \
  --workspace-lockdown \
  --scratch-dir /path/to/project/.scratch \
  -m "Investigate and prepare a minimal patch"
```

Use `--workspace-lockdown` for unattended runs where accidental writes outside
the project would be unacceptable.

## Interactive Approvals

Interactive chat surfaces can pause sensitive tool calls for a human decision.
The terminal chat supports (`/permissions` also works in your own direct
message with the bot, see [Changing it from the chat](#your-own-direct-message)):

```text
/approvals
/approvals reset
/permissions status
/permissions on
/permissions off
/permissions bypass
/permissions full
/forget
```

Use these commands when you need to inspect or reset cached approval decisions
during a chat.

### Only you answer a prompt

Answering a prompt, changing how prompts are answered, forgetting remembered
answers, raising a session's permission mode and pairing a new channel sender
are refused to a connection the gateway recognizes as an agent's
(`approvals.operator_required`, HTTP `403`): one that carries an agent token,
comes from a process the gateway spawned (Linux), or opened while an agent's
shell, background process or `execute_code` run was going. That covers
`exec.approval.resolve`, `plugin.approval.resolve`, `exec.approvals.set`,
`exec.approvals.node.set`, `exec.approval.forget`, `channels.pairing.approve`,
`POST /api/approvals/resolve`, `POST /api/approvals/settings` and
`POST /api/elevated-mode`; an `elevated` hint on `chat.send` /
`sessions.send` from such a connection is ignored. The desktop app (it holds
its own owner secret) is never refused. A web console that connected while an
agent's shell was running is: reload it once the shell has finished, or answer
in the app. Setup proposals (`setup.proposals.approve|deny`) are stricter: they
refuse an unbound connection too. The web console unlocks them with a single-use
link from `agentos console --unlock` (exchanged for a remembered proof the gateway
mints and keeps as a digest, 30 days after last use) or by presenting the gateway's
owner secret (the `operator.secret` file) in its WebSocket handshake; see
[`cli.md`](cli.md#setup-proposals-setupproposals).

The approval queue's database is not a way around this: a decision counts only
if the gateway process that asked made it, through one of the surfaces above,
on the same parameters. A row approved by writing the database directly is
read as a denial.

### Skill Signing Prompts

The bundled skills that sign with a hot-wallet key of their own —
`senior-unilp-manager` (`UNIV4_LP_PRIVATE_KEY`), `poolsdotfun-token-launcher`
(`POOLSFUN_PRIVATE_KEY`) and the GMGN skills (`GMGN_PRIVATE_KEY`) — never get
that key in a process the agent drives: not its shell, `execute_code`, a cron
script, an MCP server, a coding harness or a lifecycle hook, and an agent's
connection cannot `env.reveal` it. AgentOS hands it out only for a *direct*
command running that skill's own entry point (one command; no pipe, redirect,
substitution or `VAR=` prefix), and runs its own packaged copy of the script —
or the pinned `gmgn-cli@1.7.1` — without a shell.

When that command moves funds — `lp_write.py`/`pools_write.py --broadcast`,
`ratchet.py arm --confirm` or `clear-attention`, `gmgn-cli swap`,
`multi-swap`, `order strategy create|cancel`, `cooking create` — it waits for
you on an ordinary exec prompt that names the key and, where there is one, the
payout recipient. Unlike every other exec prompt, `bypass`, `/elevated full`,
auto-approve, a cached intent and "Stop Asking" on another prompt do not answer
it, and an unattended run (cron) is refused instead of asked. Approve each one
yourself. The unattended `ratchet.py tick --broadcast` is the exception: it
needs no prompt, but fires only the mandates whose `arm` you approved, with
the bounds you approved.

### Cached Intents

Approving a destructive action caches the *intent* — kind plus target path —
rather than the literal command, so a paraphrased retry (`rm /tmp/x` followed by
`os.remove("/tmp/x")`) proceeds without a second prompt.

The kind carries a set of *escalation capabilities*, and a cached approval
covers a retry only when its capability set is a superset of the retry's. The
capabilities are independent — they are not a single ladder:

| Capability | Meaning | Granted by |
|---|---|---|
| *(none)* | delete this one path | `rm X`, `os.remove`, `os.unlink`, `os.rmdir`, `Path(X).unlink()`, `Path(X).rmdir()` |
| `recursive` | delete the whole tree below it | `rm -r`/`-R`/`--recursive`, `shutil.rmtree(X)` |
| `parents` | may also delete empty *ancestors* | `os.removedirs(X)` |
| `force` | `rm`'s `-f`/`--force` | `rm -f`/`--force` |

So a `delete:recursive` approval covers a plain `rm X`, but a `delete:force`
approval does **not** cover `shutil.rmtree(X)` — `force` says nothing about
recursion. Escalation always re-prompts: approving `rm /tmp/logs` does **not**
authorize `rm -rf /tmp/logs`.

`/approvals` lists cached entries as `scope kind:target`, and `/forget <path>`
drops every grade recorded for that path.

The Web UI also provides an approvals surface for reviewing pending actions
outside the message scrollback.

### Image Flow Spend Prompts

An agent's `flow_run` (docs/flows.md) asks before it spends more than
`[flows].agent_cost_limit_usd` on one run, or an amount that cannot be
estimated, in its own namespace, `flow`. Every surface offers only **Allow
once** and **Deny**: no "Always Allow", no "Bypass" / "Stop Asking", and the
gateway ignores both for this namespace if a client sends them, so a spend
approval never unlocks further spend or elevates the session. A session-wide
bypass (`/elevated`, or "Stop Asking" on a shell prompt) releases pending
`exec` prompts only, never a spend. A denial sticks: for 30 minutes every
later `flow_run` of that flow in that session asks again, whatever its inputs
or cost.

### Coding-Harness (ACP) Prompts

Coding harnesses started with `sessions_spawn(runtime="acp")` (Claude Code,
Codex, Gemini CLI, ...) ask for permission through the same approval queue,
in two extra namespaces:

| Namespace | What it is | Approve means | Deny / timeout means |
| --- | --- | --- | --- |
| `acp` | The harness wants to run a command, edit a file, fetch a URL, ... Shown as `"<harness> wants to <kind>: <title>"`, for example `Codex wants to run: git push`. | Allow this one call. | Reject this call; the harness carries on without it. |
| `acp_elicitation` | The harness asks a question (a small form) or asks you to finish a step in the browser (a link). Shown as `"<harness> asks: <message>"` or `"<harness> asks you to open a link: <url>"`. | Answer: forms send their values as the resolve payload `{"content": {"<field>": <value>}}`; a link means "I finished the step". | Decline. |

How a harness prompt is answered depends on `[acp].permission_mode`:

| `permission_mode` | Behaviour |
| --- | --- |
| `ask` (default) | Every prompt waits in the approval queue for up to `[acp].approval_timeout_s` (default 900 s); no answer rejects it. |
| `approve-reads` | Reads, searches, fetches and thinking are allowed without asking; anything else is asked as above. |
| `approve-all` | Everything is allowed without asking. |
| `deny-all` | Everything is rejected without asking. |

A spawn may pick a stricter mode than the configured one, never a looser one.
When nobody can answer (an unattended cron run, or a chat that is not
[your own direct message](#your-own-direct-message)), `ask` follows
`[acp].non_interactive_permissions`: `fail` (default) ends the harness turn
with `ACP_PERMISSION_PROMPT_UNAVAILABLE`, `deny` rejects the prompt and lets
the harness continue. Questions are always declined when nobody can answer.

Choosing **Always** (or **Bypass**) on an `acp` prompt remembers the grant for
that harness session only, per tool kind and, for commands, per program and
subcommand (`git log`): it never changes the session's elevated mode and is
forgotten when the harness session closes. Interpreters, shells, package
runners (`npx`, `uvx`, `uv run`), `make`, `docker`, `curl`, `rm`-style
programs and `git push`/`reset`/`clean`/`checkout`/`restore` are never
remembered and always ask ([ACP agents](acp-agents.md#permission-modes)). Forms are asked at most three
questions at a time, a secret field always on its own; answers are cleared from
the queue as soon as the harness has them and are never logged. Questions time
out after 15 minutes.

Over RPC, `approval.list` lists pending approvals of every namespace with a
readable `title` (`params.namespace` narrows it; `params.display: true`
answers exactly as `GET /api/approvals` does), and `exec.approval.resolve`
(or `POST /api/approvals/resolve`) accepts an optional `payload` object for
form answers.

A prompt always shows the call that will actually run. When a tool hook
rewrote the call's arguments (see "Tool and request hooks" in
[Tools and Sandbox](tools-and-sandbox.md)), the prompt and the pending result
on the tool card show the rewritten command; the model is told only which of
its arguments were adjusted.

### Where a prompt reaches you

Every pending approval is listed in the web console (the approval tray on
every page, the Inbox and Settings › Approvals) and in the desktop app's
approval dialog. Beyond that:

- **Web Push.** In the web console, Settings › Notifications › *Push
  notifications for approvals* subscribes this browser (it asks for notification permission;
  it needs HTTPS or `localhost`). Each new approval is pushed with a link that
  opens it in the console's Inbox; when it is resolved a replacement notice says how —
  granted, denied, expired, or cancelled because its run was stopped. The
  push goes out from the same queue write that announces `approval.resolved`
  to consoles. Messages are encrypted
  for the subscribed browser, expire with the approval and carry only its
  title. Turn it off per gateway with `[push] web_enabled = false`.
- **Parent sessions.** An approval records `audience_session_keys`: the
  session that asked, then the sessions that spawned it (a coding harness's
  or subagent's parent, and that session's parent). The `approval.requested`
  event and `GET /api/approvals` carry it, and the chat view of any of
  those sessions shows the turn as *waiting for approval* while the child's
  prompt is pending. When the nearest such parent is delivered on Telegram,
  Discord or Slack, the prompt with *Approve* / *Deny* buttons is also sent to
  that chat.
- **Channel custody.** On Telegram, Discord and Slack, *Approve* / *Deny*
  works only in the chat the approval's session is delivered to — a DM
  session answers to its own sender, a group or channel session to members of
  that chat, a child session to its parent's chat, and the shared main DM
  session to the chat it last delivered to. A paired sender cannot resolve a
  prompt that belongs to the web console, the desktop or another chat.
  **Allow for this session** stands only for you, in your own direct message,
  on a prompt that chat's own session raised, once, and not after the session
  was reset.

## Sandbox Posture

Inspect sandbox posture:

```sh
agentos sandbox status
agentos sandbox status --json
```

Set posture:

```sh
agentos sandbox on
agentos sandbox bypass
agentos sandbox full
agentos sandbox reset
```

Restart the gateway after changing global sandbox posture:

```sh
agentos gateway restart
```

## Recommended Defaults

| Situation | Recommended approach |
| --- | --- |
| First run in a repo | `--workspace` plus `--workspace-strict` |
| Read-only investigation | `--permissions restricted` |
| Local patch with tests | `--workspace-lockdown` plus a scratch directory |
| Web UI task with writes | Keep approvals visible and review sensitive actions |
| Channel-connected agent | Conservative permissions and explicit channel setup |
| Unattended automation | Bound timeout/iterations and choose the narrowest workable permissions |

## Troubleshooting

If a tool is denied:

```sh
agentos sandbox status
agentos doctor
```

Then check:

- whether the surface supports live approvals;
- whether the workspace path is correct;
- whether cached approvals need to be reset;
- whether the task should run with a different permission profile.

Read next:

- [`tools-and-sandbox.md`](tools-and-sandbox.md)
- [`web-ui.md`](web-ui.md)
- [`channels.md`](channels.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
