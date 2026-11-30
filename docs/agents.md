# Durable Agents

AgentOS agents are named runtime profiles. Use them when different work
streams need different defaults, such as a research workspace, a writing
workspace, or a channel-facing assistant.

The built-in `main` agent is always available. Additional agents are configured
with `agentos agents`.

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
```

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

Which sessions an agent may reach, and which agents may delegate to each
other, is set in `[session_access]`; see
[`sessions.md`](sessions.md#session-access).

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
| `peer_id` | With `peer_kind`: the group or channel id, or the DM sender's id. A message in a Discord thread matches its parent channel's id too; a reply or forward quoting another channel does not. |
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
  no tool policy of its own and a disabled one none of its settings. The
  gateway logs `routing.binding_unknown_agent` /
  `routing.binding_disabled_agent` once at startup, and `agentos doctor`
  reports `agents.binding.unknown_agent` / `agents.binding.disabled_agent`
  (a channel entry whose own `agent_id` is unknown still answers with default
  settings, as before). Doctor also
  reports bindings that match no channel entry (`agents.binding.unknown_channel`),
  rules an earlier rule makes unreachable (`agents.binding.shadowed`), and
  channels that still answer as `main` while other agents exist
  (`agents.channel.unbound_default`). Against a running gateway,
  `agents.binding.restart_pending` says the config's bindings are not the
  ones it routes with yet.
- **Operator only.** An agent's own connection cannot add or remove
  bindings; the RPCs `agents.bindings.add` / `agents.bindings.remove` fail
  with `agent.operator_required` for it. Nor can it change a channel entry's
  `agent_id` through a config write (`config.set` / `config.patch`), which
  would route the whole account to it.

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
up separately only when you are sure they are no longer needed.

## Agents vs Sessions vs Skills

| Concept | Use for |
| --- | --- |
| Agent | Durable identity and defaults for a work stream. |
| Session | Conversation history and active task continuity. |
| Skill | Reusable workflow instructions or tool routines. |

Read next:

- [`sessions.md`](sessions.md)
- [`features/skills.md`](features/skills.md)
- [`channels.md`](channels.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
