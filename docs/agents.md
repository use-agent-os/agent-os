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
agentos agents unbind --agent ops --all
```

`agentos agents add ops --bind telegram:personal --bind slack:work:group=C0123`
creates an agent and binds it in one step. The `--bind` form is
`TYPE[:ACCOUNT][:group=ID|:direct=ID]`.

A binding matches on:

| Field | Matches |
| --- | --- |
| `channel` (required) | The channel entry's `type`: `telegram`, `slack`, `discord`, ... |
| `account` | The channel entry's `name`. Omitted: every entry of that type. |
| `peer_kind` | `group` (groups, channels, threads) or `direct` (DMs). |
| `peer_id` | With `peer_kind`: the group or channel id, or the DM sender's id. A Discord thread matches its parent channel's id too. |
| `guild_id` | The Discord guild (server) id. |
| `team_id` | The Slack workspace (team) id. |

Every field a binding sets must match; unset fields match anything. When
several bindings match, the most specific tier wins, and the one listed
first in config wins inside a tier:

1. `peer`: `peer_kind` + `peer_id`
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
- **An unknown or disabled agent is not an error.** The message still runs,
  with default settings, and `agentos doctor` reports
  `agents.binding.unknown_agent` / `agents.binding.disabled_agent`. Doctor also
  reports bindings that match no channel entry (`agents.binding.unknown_channel`),
  rules an earlier rule makes unreachable (`agents.binding.shadowed`), and
  channels that still answer as `main` while other agents exist
  (`agents.channel.unbound_default`).
- **Operator only.** An agent's own connection cannot add or remove
  bindings; the RPCs `agents.bindings.add` / `agents.bindings.remove` fail
  with `agent.operator_required` for it.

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
