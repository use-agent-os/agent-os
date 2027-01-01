# Durable Agents

AgentOS agents are named runtime profiles. Use them when different work
streams need different defaults, such as a research workspace, a writing
workspace, or a channel-facing assistant.

The built-in `main` agent is always available. Additional agents are configured
with `agentos agents`.

For diagrams of how routing, the team preset and session access fit together,
see [`architecture.md`](architecture.md).

## When to Create an Agent

Create a durable agent when you want a stable identity for:

- a dedicated workspace;
- a default model choice;
- a separate channel or automation target;
- a recurring task profile;
- a specialized assistant name and description.

Do not create a new agent for every conversation. Use sessions for ordinary
conversation continuity.

## List Agents

```sh
agentos agents list
agentos agents list --json
agentos agents list --tree      # template-made agents under the agent that delegates to them
```

`--json` carries `createdVia` (`operator` or `template`) and `createdBy` (the
template or role name) for agents that have them, and the agent's `subagents`
block.

## Add an Agent

```sh
agentos agents add research \
  --name Research \
  --description "Research and synthesis workspace" \
  --workspace /path/to/research \
  --model gpt-5.4-mini
```

Agent changes are written to configuration. Restart the gateway before relying
on the updated agent list:

```sh
agentos gateway restart
```

### Choose a provider and model

Leave both fields blank to use the gateway's provider and normal model routing.
Set only `model` to choose a model on that provider. A slash in the model id
does not select a different provider.

To run one agent on Ollama while the others continue to use Claude CLI,
start Ollama with a model you have installed and run
`agentos agents add analyst --provider ollama --model qwen3:8b`.
For example, these settings keep a writer on Claude and run the analyst locally.

```toml
[llm]
provider = "claude_cli"
model = "sonnet"

[[agents]]
id = "writer"
model = "opus"

[[agents]]
id = "analyst"
provider = "ollama"
model = "qwen3:8b"
```

An explicit `provider` requires a `model`. It bypasses the gateway's Pilot
Router and fallback chain. A turn or session model still takes priority
within the selected provider. Start a new session if an old one has a
different model pinned.

The active provider uses its current settings. Other providers use their
own saved `[provider_profiles.<id>]` settings, provider-specific environment
variables and built-in defaults. For example, set `OLLAMA_BASE_URL` for a
different Ollama host. For a keyed provider, set its API key environment
variable or the one named by its saved `api_key_env`. Missing credentials
fail the turn without retrying on the gateway provider.

Session titles and suggestions default to the agent's provider when set.
Explicit auxiliary task overrides, external memory, tools and delegated
agents can still use other services.

### Where an agent's workspace is

`--workspace` puts it where you say. Without it, an agent gets a folder
beside the main workspace, named after it:

| Agent | Workspace |
| --- | --- |
| `main` | `workspace_dir` (`~/.agentos/workspace` by default) |
| any other, no `workspace` set | `<workspace_dir>-<id>`, for example `~/.agentos/workspace-research` |

No agent's workspace is inside another's, so the main agent's checkpoints,
searches, `--workspace-strict` read roots and sandbox mount cover its own
files only, and writing another agent's files from `main` goes through the
same approval as any write outside the workspace.

When a workspace is the top of a git checkout (your project is the main agent's
workspace), the agent's own files there (`AGENTS.md`, `SOUL.md`, `TOOLS.md`,
`IDENTITY.md`, `USER.md`, `MEMORY.md`, `HEARTBEAT.md`, `BOOTSTRAP.md`,
`memory/`, `.agentos/`) are listed once in `.git/info/exclude`, so `git status`
stays clean and `git add -A` followed by `git reset --hard` or `git clean` does
not delete them. That file is local to the checkout: nothing in the repository
changes, a file your repository already tracks under one of those names is
unaffected, and a line you remove is not put back. Only the checkout's own
`info/exclude` is written (`.git` as a directory, or a linked worktree of your
repository): a symlinked `.git`, `info` or `exclude`, a submodule and a
`gitdir:` pointer that does not lead back to the workspace are left untouched.

Earlier releases put these agents in `<workspace_dir>/agents/<id>`. When the
gateway starts it moves each one to the new place, in one rename, with
everything in it (prompt files, `USER.md`, `MEMORY.md`, `memory/`, your
files) and its file checkpoints:

- The old path stays as a link to the new one where the platform allows it,
  so paths already written into chats, memory, scheduled jobs and harness
  sessions keep working.
- An agent whose `workspace` is set in the config is not moved, even when
  that path is under `<workspace_dir>/agents` (teams created earlier name it
  explicitly). Move one yourself by moving the folder and updating
  `workspace`.
- A folder under `<workspace_dir>/agents` that is not an agent's (no
  `[[agents]]` entry and no agent prompt file in it) is left alone.
- If the move cannot be done (another filesystem, a file held open), the
  agent keeps using the old folder and the gateway log says why
  (`agent_workspace_layout.not_moved`). If something is already at the new
  path, nothing is moved, the new path is the one in use, and the old folder
  is left for you to merge.
- A main workspace that is its own volume (a container volume mounted at
  `workspace_dir`, an external disk) keeps `<workspace_dir>/agents/<id>`: a
  folder beside it would be off the volume.

## Per-Agent Skills

By default every agent is offered every installed skill. Give an agent a
`skills` list to offer it only those, by skill name:

```sh
agentos agents add research --skills web-research,summarize
agentos agents add drafts --skills ""     # offered no skills
```

```toml
[[agents]]
id = "research"
skills = ["web-research", "summarize"]
```

- No `skills` key (the default) offers every skill; `skills = []` offers none.
- The list narrows the skills section injected into that agent's prompt and
  what `skill_list` and `skill_view` show it. Other agents, and the built-in
  `main` agent, are unaffected.
- Skills marked `always: true` are not exempt: an agent whose list leaves one
  out is not offered it.
- `skills = []` really means none, including the bundled `agentos` skill
  (AgentOS's own CLI and config guide); name `agentos` in the list if the
  agent should keep it.
- The list holds for a disabled entry too: unless
  `subagents.enforce_disabled_agents` is set, a disabled agent can still be
  spawned, and it gets only its listed skills.
- `skill_edit` and `skill_delete` refuse a skill outside the caller's list.
  The list shapes what an agent is offered; it is not a filesystem sandbox.
  Skill files stay readable and writable to an agent that has file tools.
- The list does not stop an agent from adding skills: `skill_create` and
  `skill_install_community` are not checked against it (a new skill is not
  offered to the agent unless its name is in the list), and the background
  learning review and the skill curator patch or create skills whatever any
  agent's list says.
- `agents.create` and `agents.update` accept `skills` as a list of names, or
  `null` to offer every skill again; any other value, a string included, is
  rejected. The CLI's `--skills a,b` is split by the CLI.
- `agentos doctor` reports names in a list that match no installed skill
  (`agents.<id>.unknown_skill`) and lists that leave out `agentos`
  (`agents.<id>.no_agentos_skill`), both as info findings.

## Agent Team Preset

A small team of agents that hand work to each other: a **coordinator** that
you talk to, and a **researcher**, **writer** and **reviewer** it delegates
to. One command creates all four, each with its own workspace and a written
operating contract:

```sh
agentos agents team create                      # asks to confirm
agentos agents team create --non-interactive    # no prompt
agentos agents team create --prefix editorial   # editorial-coordinator, editorial-researcher, ...
agentos agents team create --coordinator chief  # name the coordinator yourself
agentos agents team create --workspace-root ~/teams/news --json
```

Every id is checked against the config before anything is written; if one is
taken the command exits 2 and changes nothing. The four entries go into the
config in one write, and the workspaces are seeded first and removed again if
that write fails, so a failed run leaves no partial team behind. Without
`--workspace-root` each member gets its own default workspace
(`<workspace_dir>-<id>`, see [Where an agent's workspace
is](#where-an-agents-workspace-is)); with it, `<dir>/<id>`. A workspace
that already holds files keeps them (see below), and one that holds an
unfinished `BOOTSTRAP.md` or a symlinked bootstrap file is refused.

The preset writes:

```toml
[[agents]]
id = "coordinator"
name = "Chief of staff"
created_via = "template"
created_by = "team"
[agents.subagents]
allow_agents = ["researcher", "writer", "reviewer"]
delegation_mode = "prefer"
max_concurrent_children = 3   # the whole team at once; see below

[[agents]]
id = "researcher"          # writer and reviewer likewise
created_via = "template"
created_by = "team"
[agents.subagents]
allow_agents = []
```

It does not touch `tools.*`, `agents_defaults` or models: set `model` per agent
with `agentos agents add`-style edits if you want different ones. Restart the
gateway afterwards.

**Talk to the coordinator**, or route a channel to it with a binding (see
[Routing](#routing)); the command prints both:

```sh
agentos agent --agent coordinator --message "Research our top three competitors and draft a one-page summary."
agentos agents bind --agent coordinator --channel telegram --account personal
```

```mermaid
flowchart LR
  H([You]) <--> C[coordinator]
  C -->|sessions_spawn| R[researcher]
  C -->|sessions_spawn| W[writer]
  C -->|sessions_spawn| V[reviewer]
  R -. artifacts and evidence .-> C
  W -. artifacts and evidence .-> C
  V -. artifacts and evidence .-> C
```

### Role contracts

Each role is a bundled `AGENTS.md` (the file spawned sessions always load),
plus `SOUL.md` and `IDENTITY.md`, written into the agent's workspace. They are
short, plain markdown meant to be edited. All four say the same first thing:
get **human approval** before any external send, publication, purchase,
deletion or change to a production system.

- **coordinator**: stays your point of contact; splits a request into bounded
  tasks (goal, inputs, expected result), hands each to the best-suited
  specialist, checks what comes back, and reports one coherent result.
- **researcher, writer, reviewer**: do the bounded task, return artifacts and
  evidence to the coordinator, never act externally, do not delegate further,
  and do not contact you directly.

To use one role on its own:

```sh
agentos agents add research --role researcher
```

`--role` (coordinator, researcher, writer or reviewer; an unknown name lists the
valid ones) seeds `AGENTS.md`, `SOUL.md` and `IDENTITY.md` into the workspace,
fills the other bootstrap files as usual and records `created_via = "template"`
and `created_by = "<role>"`. It never overwrites a file that exists: those are
reported as kept. `--name` and `--description` still win over the role's.
`--role` does not set `allow_agents`: a single role agent has no team; add
`[agents.subagents]` yourself (see below).

### Custom roles

Instead of the four bundled roles, a team can be your own: 2 to 12 roles, each
with an id and, optionally, a name, a description, a persona, instructions,
skills, a model and an avatar. Write them in a TOML file:

```toml
coordinator = "cmo"          # optional; the first role leads otherwise

[[roles]]
id = "cmo"
name = "CMO"
description = "Owns the marketing plan and hands out the work"
persona = "You are the CMO. Brand-first, decisive, allergic to jargon."
model = "openrouter/anthropic/claude-sonnet-5.6"
avatar = "📣"

[[roles]]
id = "seo"
name = "SEO"
skills = ["seo-audit"]
instructions = "Audit page titles and meta descriptions. Report findings with evidence."
avatar = "https://example.com/seo.png"
```

```sh
agentos agents team create --roles roles.toml --prefix acme --non-interactive
```

The ids become `acme-cmo`, `acme-seo`, ... (no prefix: the role ids). The
coordinator gets `allow_agents` = every other role, `delegation_mode =
"prefer"` and `max_concurrent_children` = the number of other roles (see
[The whole team at once](#the-whole-team-at-once)); the others get
`allow_agents = []`. Each workspace gets:

| File | From |
|---|---|
| `SOUL.md` | `persona` (default: "You are <name>." and the description) |
| `AGENTS.md` | `instructions` (default: a short lead or specialist contract); the coordinator's ends with a "Your team" list that AgentOS writes |
| `IDENTITY.md` | `name`, and `avatar`: an emoji becomes `Emoji:`, an `https://` URL or a workspace image path (`png`, `jpg`, `gif`, `webp`, `svg`) becomes `Avatar:` |

`skills` and `model` go into the agent's `[[agents]]` entry, as `agents add`
would write them. A role cannot carry tools or `allow_agents`: persona text is
content, not access. Change those afterwards with `agent.set` (from chat) or
in the config. The roles are checked the same way from the CLI and from chat:

- ids are lowercase letters, digits, `-` and `_`, at most 40 characters,
  distinct, and never a path (`../x`, `a/b`), `main` or a device name; a
  prefix is at most 40 characters, and `<prefix>-<id>` at most 64;
- an `avatar` is an emoji (keycaps such as 1️⃣ included), an `https://` image
  URL, or an image path inside the agent's workspace;
- `persona` and `instructions` are at most 8 KB each, and so is the
  coordinator's `AGENTS.md` with the team roster appended;
- free text (`name`, `description`, `persona`, `instructions`, `avatar`) that
  holds a credential is refused, naming the field and never the value;
- a skill that no installed skill has is refused (when the skill list can be
  read; otherwise `agentos doctor` reports it as `agents.<id>.unknown_skill`);
- a model id is checked for shape only; there is no catalog lookup.

From chat, the same roles are one `team.create` change (see
[What the agent can ask for](#what-the-agent-can-ask-for)). The approval card
lists each role, coordinator first, with its persona and instructions folded
and shown in full when opened; an avatar URL is shown as text, never loaded:

![A pending custom team on the setup card: the CMO marked Coordinator with its persona open, then the researcher, content writer, designer, SEO and reviewer roles with their skills and avatars](assets/setup-approvals/web-card-custom-team-dark.png)

### The whole team at once

By default a parent runs two children at a time (`[subagents]
max_concurrent_children = 2`). A new team's coordinator gets
`subagents.max_concurrent_children` set to its number of specialists, so the
preset's coordinator runs its researcher, writer and reviewer together (`3`)
and a CMO with five specialists runs all five (`5`). This holds for
`agentos agents team create`, with or without `--roles`, and for `team.create`
from chat; the approval card shows the value in the coordinator's entry (in
the console) or as a `subagents.max_concurrent_children=N` line under the
change (in a chat), and the CLI prints it. A scheduled job run as the
coordinator uses the same value. Undo removes it with the team.

The gateway's own cap still applies: at most `max_nested_concurrency +
max_concurrency - subagent_reserved_slots` child runs at once across all
parents (6 with the default `[task_runtime]` and `[subagents]`; see
[Subagent lanes](configuration.md#subagent-lanes)). A team larger than that gets
that number instead, and the card and the CLI say so, naming the keys to
raise. While the coordinator's own turn runs (rather than waiting on its
children), it holds a slot too, so one fewer child may run until it waits or
ends. Nothing is written when the default lane (`agents_defaults.subagents`
or `[subagents] max_concurrent_children`, `0` = no limit) already allows the
whole team, and agents that existed before keep their settings: set
`subagents.max_concurrent_children` on them yourself (**Subagents at once** in
Settings › Agents, in the web console and the desktop app).

When you ask main and main hands the job to the coordinator, the coordinator
stays running while its specialists work. Once the last one is in, it is woken
once with all their results, and its summary goes back to main, which answers
you in the chat you asked from (the wake rules are in
[`sessions.md`](sessions.md)).

Main hears from the coordinator exactly once. If you stop main or the
coordinator, or main kills the coordinator, while the team works, the team
stops and the coordinator is reported as cancelled instead of being woken. If
main steers the coordinator meanwhile (`subagents steer`), that is a separate
exchange in the coordinator's session; the team's result still arrives once,
when the specialists are in.

A team you started yourself (at the console or in your own direct message)
works on your project without stopping to ask. Each member's own workspace is
its role folder, but it runs at your turn's permission mode, so with the
default `auto` a specialist edits files in the main agent's workspace
(`write_file`, `edit_file`, `apply_patch`) and runs ordinary commands (`pip
install`) as main does; what the mode asks about (in `auto`, a command that
cannot be undone or a secret file; in `ask`, every file change and command) asks you first, at
the console or in the DM. A member that was refused a tool call says so in its report
(`refused_tools`), which the coordinator passes on to you. See
[Subagents and teams](approvals-and-permissions.md#subagents-and-teams). A team
anyone else started (a channel stranger, an API request, an agent's connection,
a job with no mode) is refused the same calls, as before.

When the team hands coding work to harnesses over ACP, a member starts the
harness with `worktree=true`: it gets a managed git worktree of your project
(the workspace of the agent the team was started from) and runs under `[acp]
owner_worktree_mode` (unset by default: `approve-all` when your permission mode
is Auto or Bypass, so nobody is asked; under Ask each prompt comes to you), and its
completion names the worktree, the branch, what changed and the `git merge`
command; nothing is merged for you. A harness in the live workspace or an
`allowed_cwds` directory keeps the default `[acp] permission_mode = "ask"`: each
prompt comes to you, naming the specialist that asked. To let one agent's
harnesses work without asking everywhere, give that agent its own mode; they
then need `worktree=true` or a project under `[acp] allowed_cwds` (where they
start, not a boundary). The mode applies to every chain that runs as that agent,
including its channel bindings:

```sh
agentos config set acp.agent_permission_modes '{ researcher = "approve-all" }'
```

See [Subagents and teams](acp-agents.md#subagents-and-teams).

### What a team you started can manage

When you started the team yourself (at the console, or in your own direct
message), each member, at any depth, also keeps four tools every other subagent
is denied:

| Tool | What a member may do with it |
| --- | --- |
| `cron` | Schedule jobs with the grants you could give from where you started the team, read its agent's jobs, and change, run or remove the ones its chain created. See [Jobs a team you started schedules](scheduling.md#jobs-a-team-you-started-schedules). |
| `subagents` | List, steer and stop the sessions it started and the ones they started (a coordinator stops its specialist's harness). Never a session outside its own tree. |
| `agents_list` | List the configured agents. |
| `acp` | Inspect and control the harness sessions its own chain started (`status`, `cancel`, `close`, `set_mode`, `set_model` under the [harness-mode rule](acp-agents.md#permission-modes)); not `doctor`. Like for any turn, the tool is offered only where a tool policy allows it. |

```mermaid
flowchart TD
  Y(["You: console or your own DM"]) -->|start| C[coordinator]
  C -->|sessions_spawn| S[specialist]
  S -->|"sessions_spawn(runtime='acp')"| H[harness session]
  C -. "cron: add, update, run, remove<br/>its chain's jobs" .-> J[(scheduled jobs)]
  S -. "cron: its own jobs" .-> J
  C -. "subagents: list, steer, kill" .-> S
  C -. "subagents kill / acp close" .-> H
  X(["stranger, scheduled run, API turn,<br/>agent connection"]) -->|start| U[subagent]
  U -. "cron, subagents, agents_list, acp" .-> N[not offered]
```

A team anyone else started (a channel stranger or group, a scheduled job, an
OpenAI-compatible API request, an agent's own connection) gets none of the
four, and after a gateway restart a member spawned before it has none either.
`subagents` and `agents_list` are loaded with one `tool_search` call, as in any
session.

### Delegation mode

`subagents.delegation_mode` tells an agent, in its system prompt, that it works
with other agents and which ones:

| Mode | Prompt guidance |
| --- | --- |
| `prefer` | Hand work to a listed agent when it fits better than doing it yourself. |
| `suggest` | Consider handing larger or specialised work to a listed agent. |
| `off` | None; switches a global default off for this agent. |

The listed agents are the agent's `subagents.allow_agents` entries that exist,
are enabled and that `[session_access]` lets it reach (`agent_to_agent`,
`allow_pairs`); `["*"]` lists every other such agent. Only agents defined
in `[[agents]]` are listed: the built-in `main` is never advertised, even when
`allow_agents` lets `sessions_spawn` reach it. The block appears
only when the mode is set (per agent, else `[agents_defaults.subagents]`), the
agent has targets, and `sessions_spawn` is among its tools. Unset leaves the
prompt exactly as it was. It is guidance only: it never changes which tools or
agents the agent may use. `allow_agents` is what `sessions_spawn` enforces, so a
specialist with `allow_agents = []` can still spawn helpers of its own kind but
no other agent, however it is prompted.

```toml
[[agents]]
id = "lead"
[agents.subagents]
allow_agents = ["analyst"]
delegation_mode = "suggest"   # prefer | suggest | off
```

### Who may change this

Agent definitions, `subagents` and `[agents_defaults]` are yours: an
agent cannot create agents, edit `subagents` / `allow_agents` /
`delegation_mode`, or run the preset. It can ask for those changes with the
`propose_setup` tool; nothing is written until you approve the request
(see [Set up agents from chat](#set-up-agents-from-chat)). `agents.create` and `agents.update`
accept a `subagents` object (your own connection and console only; an agent caller gets
`agent.operator_required`), and `agentos agents add`, `delete`, `bind`,
`unbind` and `team create` refuse to run inside an agent's own session (they
write the config file directly; `list` and `bindings` only read). `agents_defaults`
is refused as a whole root to an agent's connection, so no field under it
(not just `subagents`) can be changed by an agent.

Which sessions an agent may reach, and which agents may delegate to each
other, is set in `[session_access]`; see
[`sessions.md`](sessions.md#session-access).

## Set up agents from chat

Ask an agent in your own chat: "set up a research team and route my Telegram work
group to it". The agent calls the `propose_setup` tool once with the whole plan, and
**when the request is yours, it is applied at once**: the agent tells you in a
sentence or two what changed, whether a restart is needed, and that you can undo it.
There is no card to approve and no unlock link. A request that is not yours (another
agent, a group chat, a scheduled or queued turn, a restricted session) waits as a
proposal for your approval instead, as [below](#when-it-waits-approval).

AgentOS has one owner: you. There are no separate kinds of user; the gateway only
tells apart requests that came from you directly (your own chat, the console or
desktop app you unlocked, your terminal, or a direct message from a sender you listed
in a channel's `setup_approvers`) from input that did not: other agents and
subagents, scheduled jobs, other members of a group chat, and content the agent read
(web pages, files, emails). Such input could be steered by someone else (prompt
injection), so a setup change it asks for waits for your approval.

```mermaid
flowchart TD
    A["propose_setup(typed changes)"] --> B{"auto_apply"}
    B -- "never" --> P
    B -- "operator or all" --> C{"Did you start this turn yourself<br/>on a proved surface?"}
    C -- "no: group chat, other agent, cron,<br/>queued / wake / goal turn, subagent,<br/>unbound connection, agent token" --> P
    C -- "yes: console, desktop or CLI that proved it is you,<br/>or a DM from a setup_approvers sender" --> D{"Unrestricted session?<br/>host exec without approval, no sandbox,<br/>no tool policy or ceiling"}
    D -- "no or unknown" --> P
    D -- "yes" --> E{"Console-only change<br/>(session access, self access)?"}
    E -- "no" --> F
    E -- "yes, auto_apply = operator" --> P
    E -- "yes, auto_apply = all,<br/>from a chat DM" --> P
    E -- "yes, auto_apply = all,<br/>console, desktop or CLI" --> F["Applied at once<br/>(same validation, revision check,<br/>doctor gate, provenance, audit)"]
    P["Pending proposal:<br/>approve in the console, desktop<br/>or a chat DM"]
    F --> N["The gateway posts its own notice:<br/>proposal id, what changed, how to undo"]
    N --> U["Undo: the inverse change"]
```

### Applied at once

A proposal is applied at once, through the same path as an approval, only when
the gateway can show **all three** of these. The gateway decides when the proposal is
filed; the agent cannot ask for it, and nothing it writes is read.

1. **You started the turn yourself, on a proved surface**: the desktop app,
   a console that proved it is you (an unlocked browser, or the gateway's owner secret, the file `operator.secret`),
   the CLI on your own account, or a direct message from a sender listed in
   `setup_approvers` of that channel (the same direct-message rules as
   [approving from chat](channels.md#approve-setup-proposals-from-chat)). This is
   judged by who started the turn, recorded when it was admitted, never by the
   envelope a turn runs in: a turn another turn queued (`sessions_send`), a wake
   after a subagent or background command, a goal continuation, a cron job and a
   subagent never count, even on your own session. Neither does an
   unbound connection (the console before it was unlocked), an agent token, or a
   process an agent's shell started.
2. **The session runs with unrestricted authority.** Host exec without an approval
   prompt for ordinary commands (permission mode `auto` or `bypass`; `auto` is the default), no
   sandbox, no tool allowlist or policy narrowing the session, `exec_command` not
   denied, no workspace lockdown or write-deny globs, and no restricting authority
   ceiling from a turn that started this one. When this cannot be established the
   session counts as restricted. Your own direct message follows
   `permissions.mode`, never above `auto`, so with the default its requests
   apply at once. When it runs at `ask` (`mode = "ask"`, an older
   `owner_dm_mode = "on"`, or `/permissions ask` in that chat) they wait; type
   `/permissions auto` in that chat (or press **Allow for this session** on a
   prompt there) for the rest of that chat session, as far as your mode allows (see
   [Your own direct message](approvals-and-permissions.md#your-own-direct-message)).

   This is a check on *who may ask*, not a claim that a shell could do the same.
   `auto` runs ordinary commands without a prompt but still asks before a secret
   file, and no mode lets a shell touch the config file. A setup
   change is written to the gateway's config by the gateway itself, so applying it at
   once grants something a shell cannot do. `auto` qualifies anyway because
   it is the default; set `auto_apply = "never"` if you do not want that.
3. **`[setup] auto_apply` is `"operator"` or `"all"`.** `"operator"` (the default)
   applies your own requests **except** the ones only the console may decide: a change
   to the requesting agent's own access, routes or persona files, an `agent.persona.set`
   that overwrites an existing agent's files, or one that widens `session_access`.
   Those stay a pending card, one click in the console or desktop app. `"all"` applies
   those at once too, from a console, desktop or CLI turn, and still never from a chat
   direct message. `"never"` keeps approval for every change; see
   [`configuration.md`](configuration.md#setup).

| Where the request came from | Decision | Why |
|---|---|---|
| Console unlocked in this browser, desktop app, or CLI (full access) | applied | you, proved by the gateway |
| Your direct message, a `setup_approvers` sender, running at `auto` (the default) | applied (not a console-only change) | you, in the chat you approve from |
| The same DM running at `ask` (`permissions.mode = "ask"` or an older `owner_dm_mode = "on"`), or with `owner_dm_mode = "off"` | pending | exec there asks first, or is off; unknown is restricted |
| Console-only change (own access, session access) from the console, desktop or CLI | pending; applied with `auto_apply = "all"` | one click, unless you opted in |
| Console-only change from a chat DM | pending, always | those need the console |
| Several messages merged into one turn (a chat debounce window, a `collect` queue) from more than one sender, or with different origins | pending | the merged text is nobody's own request |
| Group chat, or a DM from anyone else | pending | not you |
| Console before it was unlocked (unbound), agent token, exec window | pending | proves nothing, or is an agent |
| `sessions_send` from another session, wake, goal continuation, cron, subagent | pending | derived work is never your own turn |
| Restricted, sandboxed or tool-policy session | pending | it does not have the authority a shell would |
| `[setup] auto_apply = "never"` | pending | switched off |

**The gateway announces every automatic apply.** The moment a proposal is applied (or
fails) at once, the gateway itself posts a fixed notice into the requesting session
(the proposal id, the number of changes, whether a restart is needed and how to undo it)
and, for a chat direct message, sends the same text to that chat. It does not depend on
what the agent says next: an agent that stays silent or words it differently cannot
hide a change. The notice never repeats the agent's own summary.

**What this does and does not cover**

| Covered | Not covered |
|---|---|
| Text from other senders, other agents and derived turns (queued, wake, goal, cron, subagent, recovered after a restart, heartbeat, hook, flow) never counts as yours, and merging messages never promotes it | A process of your own OS user outside the agent's exec tree can read what you can: the gateway's owner secret, and a remembered browser's proof ([`web-ui.md`](web-ui.md#remembered-browsers)) |
| An agent can undo only what it requested; your Undo replaces an agent's pending one | An exec-capable agent that escaped the descendant check is treated as that process, not as an agent |
| `[setup]` cannot be changed by an agent or an unproved console | A `bypass` session already trusts the agent with its shell, but auto-apply adds config writes the sensitive-path floor would block there |
| Every automatic apply is announced by the gateway and recorded (`decidedBy.surface = "auto"`) | Undo reverts config; workspace folders an undone team created stay on disk |

What the agent receives is either `status: "applied"` (with the changes, whether a
restart is needed, and the proposal id to undo) or `status: "pending"` (with where to
approve it). It reports an applied change in one or two sentences, and never calls a
pending one done. The proposal is stored as applied with `decidedBy.surface =
"auto"` and the surface the turn came from (`origin`), the agents it created carry
`created_via = "agent_proposal"`, and the structured log records
`setup.proposal.created` with the decision and `setup.proposal.applied`. A change
that does not apply on the way (the config moved, the doctor gate) is recorded as
failed and nothing is written. The gateway's own notice (above) is posted either way.

### Undo

Every applied proposal can be undone in one action: **Undo** on its card (web and
desktop), the `setup.proposals.revert` RPC, or by asking the agent, which calls
`propose_setup` with only `undo` set to the proposal id. The undo is the inverse of the
stored diff and is recorded as a proposal of its own (`kind = "revert"`, linked to the
original), applied by the same path. It follows the same rules as any request: your own
turn on a proved surface applies it at once, anything else files a pending undo.

It is **refused, with the paths named**, when the config changed since in a way the
undo would overwrite (an agent or route you edited, removed or re-added by hand): change
it back yourself, or ask for the setup you want now. An undo that would leave an error
in the routing config is refused too. Undoing a team removes the agents it created and
their routes; **their workspace folders stay on disk**, and the result says where (a
team with the same ids cannot be created again until those folders are removed or their
unfinished `BOOTSTRAP` files finished). An undo is not itself undoable, and each proposal
can be undone once.

### What the agent can ask for

| Change (`op`) | Fields | What it does |
|---|---|---|
| `agent.create` | `agent_id`, `name?`, `role?`, `description?`, `model?` | adds an `[[agents]]` entry; `role` seeds the bundled role files |
| `team.create` | `prefix?`, `coordinator?`, `roles?` | the four-agent team preset, as `agentos agents team create`; with `roles` (2 to 12, see [Custom roles](#custom-roles)) your own team, as `--roles`. Counts as one change whatever its size |
| `binding.add` | `agent_id`, `match`, `comment?` | routes a chat to an agent |
| `binding.remove` | `match`, `agent_id?` | stops a route |
| `agent.set` | `agent_id`, `skills?`, `model?`, `delegation_mode?`, `allow_agents?` | changes an existing agent |
| `session_access.set` | `visibility?`, `agent_to_agent?`, `allow_pairs?` | changes `[session_access]` |
| `agent.persona.set` | `agent_id`, `persona?`, `instructions?`, `name?`, `avatar?`, `overwrite?` | writes the agent's `SOUL.md`, `AGENTS.md` and `IDENTITY.md`; a file already there is replaced only with `overwrite: true`. `name` and `avatar` change only those lines of an existing `IDENTITY.md` |

`match` takes `channel` (required), `account`, `peer_kind` (`direct` or `group`),
`peer_id`, `guild_id` and `team_id`. A proposal holds at most 10 changes; a
`team.create` with up to 12 roles is one of them, so a six-role team plus nine
routes fits in one proposal.

`agent.persona.set` changes no config, so it has no diff rows; the risk notes say
which files it writes and that Undo leaves them as they are. `name` is the name
the agent goes by (`IDENTITY.md`); the `name` in its `[[agents]]` entry, the label
the console and `agentos agents list` show, stays as it is. A proposal that only
sets personas leaves `config.toml` untouched when applied and has no Undo (the
gateway refuses it with `not_revertable`); file another persona change instead. Like a custom role,
it carries no tools or `allow_agents`. `AGENTS.md` and `SOUL.md` are the agent's
system prompt, so it is decided like `agent.set`: only in the console when it
targets the requesting agent itself, or when it overwrites (`overwrite: true`) the
files of an agent that existed before the proposal. Setting the persona of an agent
the same proposal creates, or filling in a file another agent does not have yet, can
be approved from a chat. `main` is refused: its files are yours to edit in its
workspace. Without `overwrite`, a proposal that would replace an existing file is
refused when it is filed. A failed apply puts back every file it replaced.

Filing validates and never writes config by itself; applying does. The change is
checked against a copy of the config:
an unknown agent, a taken id, a route another rule already has, an unknown role
or a field outside the list is refused at once. Free text (`summary`, `name`,
`description`, `comment`, and a role's or `agent.persona.set`'s `persona`,
`instructions` and `avatar`) that holds a credential is refused too; the refusal
names the field, never the value. The exact diff and plain-language risk notes are
computed from the config, not from the agent's words; for example
`moves telegram group=-100 from main to ops` or `widens session access: visibility
self -> all`. A route with no `peer_id` says it takes every message on its channel.
Moving a chat is a `binding.remove` and a `binding.add` of the same `match` in one
proposal; the note then says it moves the chat. Clearing an agent's `allow_agents`
(`null`) is flagged as a widening, and a change to `allow_pairs` is judged by the
pairs it allows: an empty list allows every pair, so naming one narrows it. The
proposal is then applied at once if it is your own request (above), and
otherwise waits as `pending` for 30 minutes; an agent has at most five pending at a
time. A waiting proposal is decided in the console or desktop app, from a chat
channel (below), or through the `setup.proposals.*` RPCs (see
[`cli.md`](cli.md#setup-proposals-setupproposals)).

You see the summary, the diff, the risks, the agents and channels
affected, and the requesting agent and session. The content hash that an approval
must present covers the summary, the operations, the diff, the risks, the base
config revision and the requester. It binds what you read and catches a
stored row changed after that, so a stale or tampered approval is refused. It is
not authentication: it proves nothing about who presses approve. Approving applies
the change through the same registry that `agentos agents` uses, records
`created_via = "agent_proposal"` and `created_by` = the requesting agent, and
keeps the decision on the proposal. Agent and routing changes take effect after a
gateway restart; the result says so. Approval is refused when the content hash
does not match, the proposal expired or was already decided, or the change would
leave an error-level doctor finding. The config is checked again just before it is
written: if it changed in the file during the approval, the proposal fails as
`stale_revision` and the config is left as it was. A failed write changes nothing.
A gateway that stops while it applies an approved proposal marks it `interrupted`
at its next start; the requester is told to check the config.

The outcome is posted into the requesting chat as a notice. The notice is fixed
wording with the proposal id, its status and the number of changes. It never
repeats the summary or any text the agent wrote, and it asks for nothing and cannot
decide anything: a decision is an owner-only RPC (see
[`cli.md`](cli.md#setup-proposals-setupproposals)), refused on every connection an
agent holds, including the exec window of a turn that a wake, a cron job or a
queued message started. `propose_setup` is not available to subagents.

Each proposal is approved on its own. Standing grants (approving a class of changes
once) are not part of this.

### When it waits: approval

A request that is not your own, or that runs in a restricted session, waits
for approval. A request such as "set up a research team and route my Telegram work group to it",
"give the writer only the docs skills" or "let the coordinator delegate to the
reviewer" becomes one `propose_setup` call. The bundled `agentos` skill has worked
examples for it; the agent asks for what is missing first (which chat, which
team), files the proposal, and tells you the id, what it changes and where to
approve it. It does not report the setup as done until the outcome notice arrives.

```mermaid
sequenceDiagram
    participant U as You (chat)
    participant A as Agent
    participant G as Gateway
    participant C as Approver DM / console
    U->>A: "set up a research team and route this group to it"
    A->>G: propose_setup(one proposal, typed changes)
    G-->>A: pending, id, where to approve
    A->>U: "Filed sp_..., approve it in the console or your DM"
    G->>C: card with Approve / Deny (approvers only, DM only)
    C->>G: press (id + content hash), or the console decision
    G->>G: approver, DM, hash, TTL, revision checks, then apply
    G-->>C: every card closed ("Approved by ...")
    G-->>A: notice: approved / denied / expired
    A->>U: reports the outcome
```

Where you can approve:

- **The console or desktop app** (your own surfaces).
- **A direct message with the bot** on Telegram, Slack or Discord, if the channel
  entry lists you in `setup_approvers` (see
  [Approve setup proposals from chat](channels.md#approve-setup-proposals-from-chat)).
  The card has Approve and Deny buttons; it is never sent to a group or a thread,
  and a free-text "yes" never approves.
- **Email**, with a one-time code that only the console shows: send
  `/approve-setup <id> <code>` from a listed address. The code is never sent over
  a channel. The `setup.proposals.code` RPC mints it; the card in the web console and the
  desktop app (**Approve from email**) shows it once.

Some proposals can only be decided in the console: those that widen `session_access`,
and those where the requesting agent changes its own definition, its own routes or an
`allow_agents` list that names it (`requiresConsole`, set when the proposal is filed).
Their cards in chat have no buttons and say where to go. A card that would not fit the
platform's size limit has no buttons either; nothing on a card is ever cut.

Whichever way it is decided, the other surfaces follow: the cards in chat are
rewritten as approved, denied or expired, and an old button is refused. A decision
from a channel is recorded on the proposal as `decidedBy` with `surface`
`channel` (or `channel_code`), the channel entry's name and the approver's user id.

### The approval card

You decide on a card in the web console (inline in the chat that asked,
and in the Inbox) and in the desktop app (above that chat's composer, and in
**Needs you**). The flow, end to end:

1. You ask an agent in chat: "set up a research team and send our work group to
   it". The agent files one proposal and says it is waiting for your approval.
2. A card appears in that chat and in the Inbox. It shows the agent's one-line
   summary in a set-apart box marked as its own words (plain text, never rendered
   as markdown or HTML), the risk notes (for example `moves telegram
   group=-1001234567890 from main to research-coordinator`) in a warning box, the
   typed operations, the agents (with their avatars) and channels it touches, the
   exact config diff (new entries folded; changes show before and after with `−` and
   `+` signs, and the raw JSON is one click away), who asked (agent and chat), and
   a countdown to its 30-minute expiry.
3. **Approve** sends the proposal id and the content hash the card showed;
   **Deny** takes an optional reason. **Edit** opens Settings › Agents with the
   new-agent form prefilled from an `agent.create` change; saving applies it as
   your own change and denies the request. Edit appears only where a form exists
   (agents); teams, routes and session access are approved or denied as filed.
4. The card then shows the result: **Applied** (with **Restart required** and a
   **Restart now** button that does a safe restart, draining active chats first),
   **Denied** with the reason, **Failed** with the cause, **Expired**, or **Out of
   date** (the config changed after the agent asked; nothing was written, and
   **Ask the agent to propose again** sends that into the chat).

![A pending setup request in the web console: the agent's words in a set-apart box, a warning that it moves a Telegram group, the operations, the agents it affects with avatars, the exact diff and Approve / Deny](assets/setup-approvals/web-card-inline-pending-dark.png)

In the web console, deciding needs an unlock, **once per browser**: until you open the
single-use link `agentos console --unlock` prints (copy it into your browser; it is never
opened for you; or paste the gateway's owner secret), the card says **This browser is
locked** and its buttons are disabled; **Unlock** beside that opens the dialog **Unlock this
browser** with both ways. Settings › Agents is read-only the same way. After that unlock the browser is
**remembered**: it stays unlocked across tabs and gateway restarts until 30 days after
you last use it (`[setup] console_remember_days`, never more than 90 days after you unlocked it), is listed in Settings › Approvals
(marked **This browser**, with **Forget**), and `agentos console --lock-all` forgets every
one. See [`web-ui.md`](web-ui.md#remembered-browsers) for what that costs. The
desktop app holds the secret for a gateway it started and decides without it. A
request that only the console may decide says "Approve here: chat channels can't
approve this"; a decided card says who decided it ("Approved by ... on <channel>").
See [`web-ui.md`](web-ui.md#setup-requests) and
[`cli.md`](cli.md#setup-proposals-setupproposals).

## Use an Agent With Sessions

Filter sessions by agent:

```sh
agentos sessions list --agent research
```

Create scheduled work for an agent:

```sh
agentos cron add \
  --agent research \
  --every 1h \
  --job-kind agent_turn \
  --text "Summarize new research notes" \
  --name research-hourly-summary
```

A scheduled turn works alone by default. To run a team on a schedule, schedule
its coordinator with `--delegation`: the turn may then start the agents in its
`allow_agents` and wait for their results inside the run. See
[`scheduling.md`](scheduling.md#delegate-to-subagents).

You can drive a team from your phone too. Your own direct message with the bot
(a sender listed in that channel entry's `setup_approvers`) gets the console's
tools for this, `agents_list`, `subagents` and coding agents included, and the
agents it starts count as started by you, under the same tool, elevation and
sandbox limits as your message. A subagent's or coding agent's approval prompt
comes back to that chat with **Approve** / **Deny** buttons. To stop being asked
for the rest of a session, press **Allow for this session** on a prompt of your
own chat, or type `/permissions auto` there (a command that cannot be undone
and a secret file still ask). See
[Your own direct message](approvals-and-permissions.md#your-own-direct-message).

Each channel entry answers as one agent, its `agent_id` (default `main`).
Bindings can send part of a channel's traffic to another agent; see
[Routing](#routing).

## Routing

One Telegram bot, Slack workspace or Discord bot can serve several agents.
A binding routes the inbound messages it matches to an agent; everything
else keeps going to the channel entry's `agent_id`.

```sh
# The ops group on the "personal" Telegram bot goes to the ops agent.
agentos agents bind --agent ops --channel telegram --account personal \
  --peer-kind group --peer -1001234567890

# Every message from one Slack workspace goes to support.
agentos agents bind --agent support --channel slack --team T012345

# One Discord guild goes to community.
agentos agents bind --agent community --channel discord --guild 123456789012345678

agentos agents bindings            # rules, in the order they are tried
agentos agents list --bindings     # agents with their rules
agentos agents unbind --agent ops --channel telegram --account personal \
  --peer-kind group --peer -1001234567890
agentos agents unbind --index 2    # one rule by its # in `agents bindings`
agentos agents unbind --agent ops --all
```

`agents bind` refuses an agent no `[[agents]]` entry defines (usually a
typo); `--force` writes the rule anyway, for an agent you are about to add.
`unbind --index N` removes exactly rule `#N`, even when another rule is
identical; `--agent` and the match flags given with it must be that rule's,
so an index that went stale fails instead of removing another rule.

`agentos agents add ops --bind telegram:personal --bind slack:work:group=C0123`
creates an agent and binds it in one step. The `--bind` form is
`TYPE[:ACCOUNT][:group=ID|:direct=ID]`; everything after `group=` / `direct=`
is the peer id, so it may contain `:` (`matrix:home:group=!room:example.org`).

A binding matches on:

| Field | Matches |
| --- | --- |
| `channel` (required) | The channel entry's `type`: `telegram`, `slack`, `discord`, ... |
| `account` | The channel entry's `name`. Omitted: every entry of that type. |
| `peer_kind` | `group` (groups, channels, threads) or `direct` (DMs). |
| `peer_id` | With `peer_kind`: the group or channel id, or the DM sender's id. A message in a Discord thread matches its parent channel's id too, once the gateway knows the thread's parent (from Discord's thread events, or the thread's own starter message); a reply or forward quoting another channel does not. |
| `guild_id` | The Discord guild (server) id. |
| `team_id` | The Slack workspace (team) id. |

Slack ids are upper-case: a Slack `team_id` or `peer_id` is stored upper-case,
so `t012345` and `T012345` are the same rule.

Every field a binding sets must match; unset fields match anything. When
several bindings match, the most specific tier wins, and the one listed
first in config wins inside a tier:

1. `peer`: `peer_kind` + `peer_id`. A rule for the thread itself wins over
   a rule for its parent channel, wherever each is listed.
2. `peer_kind` alone
3. `guild_id`
4. `team_id`
5. `account`
6. `channel` alone

No match: the channel entry's `agent_id` answers, as it does without any
bindings.

Things to know:

- **Restart required.** Bindings are read when the gateway starts its
  channels: run `agentos gateway restart` after a change.
- **A moved chat starts a new session.** The agent is part of the session
  key, so a chat bound to another agent starts fresh under that agent. The
  previous agent's history stays in storage.
- **Bindings do not grant access.** Pairing and `allowed_user_ids` still
  decide who may talk to the bot.
- **A binding to an unknown or disabled agent falls back.** The message
  still runs, as the channel entry's `agent_id`: an unknown agent would have
  no tool policy of its own and a disabled one none of its settings. It does
  not go to the next rule that matches: a typo in a rule for one chat would
  otherwise hand that chat to a broader rule written for other chats. The
  gateway logs `routing.binding_unknown_agent` /
  `routing.binding_disabled_agent` once at startup, and `agentos doctor`
  reports `agents.binding.unknown_agent` / `agents.binding.disabled_agent`
  (a channel entry whose own `agent_id` is unknown still answers with default
  settings, as before). Doctor also
  reports bindings that match no channel entry (`agents.binding.unknown_channel`),
  rules an earlier rule makes unreachable (`agents.binding.shadowed`), and
  channels that still answer as `main` while other agents exist
  (`agents.channel.unbound_default`). Against a running gateway,
  `agents.binding.restart_pending` says the config's bindings would route some
  message differently from the ones it routes with. Moving a rule, or editing
  a `comment`, without changing where any message goes is not reported.
- **Owner only.** An agent's own connection cannot add or remove
  bindings; the RPCs `agents.bindings.add` / `agents.bindings.remove` fail
  with `agent.operator_required` for it. Nor can it change a channel entry's
  `agent_id` through a config write (`config.set` / `config.patch`), which
  would route the whole account to it. Adding the same account again under
  another name keeps the `agent_id` it had. An email entry that answers as an
  agent other than `main` can't be removed or given other addresses
  (`imap_username`, `from_address`) by an agent's write: the addresses are
  what identify the mailbox, so a later write could otherwise add it back on
  `main`. Remove or re-address it yourself.

The same rules in `config.toml`:

```toml
[[bindings]]
agent_id = "ops"
comment = "Ops group"
[bindings.match]
channel = "telegram"
account = "personal"
peer_kind = "group"
peer_id = "-1001234567890"
```

## Delete an Agent

```sh
agentos agents delete research
agentos agents delete research --force
```

Deleting an agent entry leaves workspace files and state untouched. Clean those
up separately only when you are sure they are no longer needed. The deleted id
is also removed from every other agent's `subagents.allow_agents` (the console
and `agents.delete` do the same, and `agents.delete` returns those agents' ids
as `removedFromAllowAgents`); a list that held only it stays `[]`, so that
agent still delegates to no one. Bindings and `session_access.allow_pairs` that
name it are left for you: `agentos doctor` reports them.

## Agents vs Sessions vs Skills

| Concept | Use for |
| --- | --- |
| Agent | Durable identity and defaults for a work stream. |
| Session | Conversation history and active task continuity. |
| Skill | Reusable workflow instructions or tool routines. |

Read next:

- [`architecture.md`](architecture.md)
- [`sessions.md`](sessions.md)
- [`features/skills.md`](features/skills.md)
- [`channels.md`](channels.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
