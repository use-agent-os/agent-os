# Multi-Agent Architecture

How several agents share one gateway: which agent an inbound message reaches,
how a team of agents hands work around, what happens to the subagents a turn
spawns, and which sessions an agent's tools may reach. This page is the
overview; each section links to the page that documents the commands and
settings.

![Channels on the left feed a central hub, which routes to three agent cards, each with subagent cards beneath it](assets/architecture/architecture-hero.png)

*Illustration generated with an image model; the diagrams below are the reference.*

Use this page when you run more than the built-in `main` agent: a second agent
bound to a channel, the team preset, or agents that spawn subagents. With one
agent and no bindings, every message goes to `main` and none of the policies
here restrict anything.

| Part | What it decides | Detailed page |
| --- | --- | --- |
| [Routing](#routing) | Which agent answers an inbound message | [`agents.md#routing`](agents.md#routing) |
| [Agent team](#agent-team) | Which agent may delegate to which | [`agents.md#agent-team-preset`](agents.md#agent-team-preset) |
| [Subagent lifecycle](#subagent-lifecycle-and-the-session-panel) | How child sessions run, end and report back, and where you see them | [`sessions.md`](sessions.md#abort-a-running-turn), [`web-ui.md#session-tab`](web-ui.md#session-tab) |
| [Session access](#session-access-decision) | Which sessions an agent's session tools reach | [`sessions.md#session-access`](sessions.md#session-access) |
| [Messages between sessions](#messages-between-sessions) | How one session asks another, gets its answer, and may steer or stop its turn | [`sessions.md`](sessions.md#session-access) |

Each picture is followed by the same content as a Mermaid diagram, which is
the searchable text of the picture.

## Routing

![Multi-agent routing: channel entries feed the bindings resolution with its six tiers, which routes to the agents ops, support and main; each agent has sessions, one with two subagent child sessions; the session access policy sits under them inside the gateway](assets/architecture/architecture-routing-dark.png)

```mermaid
flowchart LR
  subgraph GW[Gateway]
    direction LR
    subgraph CH[Channel entries]
      T["telegram, account personal"]
      S["slack, account work"]
      D["discord, account community"]
    end
    subgraph RT["[[bindings]] resolution: most specific tier wins, config order breaks ties"]
      direction TB
      B1["1 exact peer: peer_kind + peer_id"] --> B2["2 peer kind: peer_kind"]
      B2 --> B3["3 guild: guild_id"] --> B4["4 team: team_id"]
      B4 --> B5["5 account: account"] --> B6["6 channel: channel"]
    end
    FB["Fallback: the channel entry's agent_id (default main)"]
    subgraph AG["Agents: workspace, model, tools, skills allowlist"]
      OPS[ops]
      SUP[support]
      MAIN[main]
    end
    subgraph SE[Sessions]
      SO["session agent:ops:…"]
      K1[subagent child session]
      K2[subagent child session]
      SS["session agent:support:…"]
      SM["session agent:main:…"]
    end
    POL{{"Session access policy [session_access]"}}
    T --> RT
    S --> RT
    D --> RT
    RT -->|match| OPS
    RT -->|match| SUP
    RT -.->|"no rule matches, or the rule names an unknown or disabled agent"| FB
    FB -.-> MAIN
    OPS --> SO
    SUP --> SS
    MAIN --> SM
    SO --> K1
    SO --> K2
    SO -.->|"session tools reaching another agent's session"| POL
    POL -.-> SS
  end
```

- A channel entry (`telegram`, `slack`, `discord`, ...) has an `agent_id`,
  `main` unless you set it. `[[bindings]]` send the messages they match to
  another agent.
- When several bindings match, the most specific tier wins: exact peer
  (`peer_kind` + `peer_id`), then `peer_kind` alone, `guild_id`, `team_id`,
  `account`, and `channel` alone. Inside a tier the rule listed first in the
  config wins.
- No match falls back to the channel entry's `agent_id`. So does a binding
  that names an unknown or disabled agent.
- Each agent has its own workspace, model, tool policy and, optionally, a
  `skills` allowlist ([`agents.md#per-agent-skills`](agents.md#per-agent-skills)).
- The agent is part of the session key (`agent:ops:…`), so a chat bound to
  another agent starts a new session. A subagent is a child session of the
  session that spawned it.
- The CLI, the web console and the desktop app name the agent themselves
  (`agentos agent --agent ops ...`); bindings only route channel traffic.
- Bindings are read when the gateway starts: run `agentos gateway restart`
  after changing them.

Commands and the full match table: [`agents.md#routing`](agents.md#routing).
Config keys: [`configuration.md#agent-routing-bindings`](configuration.md#agent-routing-bindings).
Channel setup: [`channels.md`](channels.md).

## Agent Team

![Agent team: you talk to the coordinator, which spawns the researcher, the writer and the reviewer; artifacts and evidence return to the coordinator; specialists do not delegate to other agents; human approval comes before external actions](assets/architecture/architecture-team-dark.png)

```mermaid
flowchart LR
  H([You])
  G{{"Human approval first: external send, publication, purchase, deletion, production change"}}
  C["coordinator: allow_agents = [researcher, writer, reviewer], delegation_mode = prefer"]
  R["researcher: allow_agents = []"]
  W["writer: allow_agents = []"]
  V["reviewer: allow_agents = []"]
  RH[helper of its own kind]
  WH[helper of its own kind]
  VH[helper of its own kind]
  H -->|request| C
  C -->|one result| H
  C -.->|before acting externally| G
  G -.->|asks you| H
  C -->|sessions_spawn| R
  C -->|sessions_spawn| W
  C -->|sessions_spawn| V
  R -.->|artifacts and evidence| C
  W -.->|artifacts and evidence| C
  V -.->|artifacts and evidence| C
  R -.-> RH
  W -.-> WH
  V -.-> VH
```

- `agentos agents team create` writes four agents: a **coordinator** you talk
  to and a **researcher**, **writer** and **reviewer** it delegates to.
- The only delegation edges are the coordinator's:
  `allow_agents = ["researcher", "writer", "reviewer"]`. Each specialist has
  `allow_agents = []`: it can still spawn helpers of its own kind, but no
  other agent. There is no edge between specialists and none back to the
  coordinator; results come back as the spawn's completion.
- Specialists return artifacts and evidence to the coordinator, never act
  externally and do not contact you directly.
- All four role contracts start with the same rule: get human approval before
  any external send, publication, purchase, deletion or change to a
  production system.
- `delegation_mode = "prefer"` is prompt guidance only. `allow_agents` is
  what `sessions_spawn` enforces.

The preset, role contracts and delegation modes:
[`agents.md#agent-team-preset`](agents.md#agent-team-preset).

## Subagent Lifecycle and the Session Panel

![Subagent lifecycle: a parent turn calls sessions_spawn, child sessions go from queued to running to done, failed or cancelled, and the completion wake returns to the parent; beside it the Session panel with Changes and five subagents, the gateway methods it reads, and the sidebar tree](assets/architecture/architecture-subagent-lifecycle-dark.png)

```mermaid
flowchart TB
  P["Parent session: a turn is running"]
  subgraph KIDS["Child sessions (subagents)"]
    direction LR
    Q[queued] --> RUN[running]
    RUN --> DONE[done]
    RUN --> FAIL["failed (also a timeout, an abandoned or a blocked run)"]
    RUN --> CAN[cancelled]
  end
  WAKE["Completion wake: runs under the authority ceiling of the turn that spawned the child"]
  P -->|sessions_spawn| KIDS
  KIDS -->|every child of the group has ended| WAKE
  WAKE -->|wakes the parent| P

  subgraph UI["Session panel (web and desktop)"]
    ENV["Environment: Changes +83 −6"]
    SUBS["Subagents: avatar, status, label, duration"]
  end
  TREE["Sidebar tree (web and desktop): child sessions under their parent"]
  M1[checkpoints.summary] -.-> ENV
  M2[checkpoints.diff] -.-> ENV
  M3[sessions.children] -.-> SUBS
  M4["sessions.changed with parent_session_key"] -.-> SUBS
  KIDS -.-> M3
  KIDS -.-> M4
  KIDS -.-> TREE
```

- A turn calls `sessions_spawn` once per child; the call returns at once.
  Each child is a session of its own.
- A child is `queued`, `running`, then `done`, `failed` (also a timeout, an
  abandoned run or one a request hook blocked) or `cancelled`. At most
  `subagents.max_concurrent_children` children of one parent run at a time
  (default 2); the rest stay `queued` in spawn order.
- When the children of a spawn group have ended, the parent session is woken
  once with their results. The wake turn runs under the authority ceiling of
  the turn that spawned the child, never more: a child a channel turn
  spawned does not wake its parent with your reach.
- A scheduled run is the exception: it is one-shot, so nothing under it is
  ever woken. Its `sessions_yield` waits for the children and returns their
  results in the same turn, and every subagent under the run does the same
  for its own children (a job needs `--delegation` to spawn at all); see
  [`scheduling.md`](scheduling.md#delegate-to-subagents).
- The **Session** panel of the web console and the desktop app reads
  `checkpoints.summary` (lines added and removed since the session's first
  checkpoint), `checkpoints.diff` (the changed files' diff) and
  `sessions.children` (the runs the session spawned, in spawn order). It
  stays live through `sessions.changed`: a child's event carries
  `parent_session_key`, so the panel showing that parent refreshes.
- Both sidebars list child sessions under the session that spawned them,
  with the same avatar as the panel. An avatar is drawn from the child's
  session key alone, so it is the same in every client.

Concurrency, restarts and wake delivery:
[`sessions.md#abort-a-running-turn`](sessions.md#abort-a-running-turn).
The panel: [`web-ui.md#session-tab`](web-ui.md#session-tab) and
[`desktop-app.md#session`](desktop-app.md#session). The sidebar tree:
[`web-ui.md#layout-and-routes`](web-ui.md#layout-and-routes) and
[`desktop-app.md#subagents-under-their-session`](desktop-app.md#subagents-under-their-session).
The methods:
[`http-api.md#session-children-and-workspace-changes`](http-api.md#session-children-and-workspace-changes).

## Session Access Decision

![Session access decision as six checks in order: a caller that is you (the gateway owner), policy at its defaults, the caller's own session, visibility (self, spawned by the caller, tree, agent, all), the pair policy, and allow_agents for spawn and send](assets/architecture/architecture-session-access-dark.png)

```mermaid
flowchart TB
  S(["A session tool reaches for a target session"])
  C1{"1 Is the caller you, the owner? Your CLI or web console, judged by the original requester, not the envelope a queued turn runs in"}
  C2{"2 Policy at its defaults? visibility = all, agent_to_agent = true, allow_pairs = []"}
  C3{"3 The caller's own session?"}
  V1{"4 visibility = self?"}
  V2{"The caller spawned the target, at any depth?"}
  V3{"visibility = tree?"}
  V4{"visibility = agent?"}
  V5{"Same agent?"}
  P1{"5 Pair policy: same agent?"}
  P2{"agent_to_agent = false?"}
  P3{"allow_pairs empty, or lists [caller, target] (* matches any agent)?"}
  A1{"6 sessions_spawn or sessions_send to another agent?"}
  A2{"The caller's subagents.allow_agents is set?"}
  A3{"It lists the target, or *?"}
  A4{"A tool policy narrowed the caller?"}
  OK([Allowed])
  NO([Refused, or hidden like a missing session])
  SP(["sessions_spawn of another agent (no target session yet)"])
  S --> C1
  SP -->|agent caller| P1
  SP -->|"you, the owner: skips the pair policy"| A2
  C1 -->|yes| OK
  C1 -->|no| C2
  C2 -->|yes| OK
  C2 -->|no| C3
  C3 -->|yes| OK
  C3 -->|no| V1
  V1 -->|"yes (only a page of a spawned child's final answer stays readable)"| NO
  V1 -->|no| V2
  V2 -->|yes| A1
  V2 -->|no| V3
  V3 -->|yes| NO
  V3 -->|no| V4
  V4 -->|yes| V5
  V5 -->|yes| OK
  V5 -->|no| NO
  V4 -->|"no: visibility = all"| P1
  P1 -->|yes| OK
  P1 -->|no| P2
  P2 -->|yes| NO
  P2 -->|no| P3
  P3 -->|no| NO
  P3 -->|yes| A1
  A1 -->|"no: a read, list, yield or pin, or the same agent"| OK
  A1 -->|yes| A2
  A2 -->|yes| A3
  A3 -->|yes| OK
  A3 -->|no| NO
  A2 -->|no| A4
  A4 -->|no| OK
  A4 -->|yes| NO
```

One check covers `sessions_send`, `sessions_list`, `sessions_history`,
`sessions_yield`, `session_pin`, `session_search`, the transcript hits of
`memory_search`, the `acp` tool and session-bound `cron` jobs. In order:

1. **Your own caller.** A turn from your CLI or web console is not
   limited by `[session_access]`. The caller is judged by the original
   requester, not by the envelope a queued turn runs in: a turn a channel or
   another agent queued on a console session is not yours.
2. **Default policy.** With `visibility = "all"`, `agent_to_agent = true` and
   no `allow_pairs`, nothing is restricted.
3. **Own session.** The session the tool is called from is always reachable.
4. **`visibility`.** `self` hides every other session (only a page of a
   spawned child's final answer stays readable). Otherwise a session the
   caller spawned, at any depth, is reachable, even on another agent. `tree`
   stops there. `agent` adds the caller agent's other sessions. `all` goes on
   to the pair policy.
5. **Pair policy.** Sessions of the same agent pass. `agent_to_agent = false`
   refuses every other pair; otherwise an empty `allow_pairs` allows all
   pairs, and a non-empty one must list `[caller, target]` (`*` matches any
   agent, and pairs are directional).
6. **`allow_agents`.** A cross-agent `sessions_spawn` or `sessions_send` must
   also pass the caller agent's `subagents.allow_agents`, whatever let it
   through above. A spawn has no target session yet, so it starts at the pair
   policy; a spawn you start yourself skips the pair policy but still obeys
   `allow_agents` when it is set. When it is not set, the call is allowed
   unless a tool policy narrowed the caller.

A hidden session answers exactly like a missing one (`Session not found`),
and a refusal names the setting that refused it.

Every mode and its exceptions: [`sessions.md#session-access`](sessions.md#session-access).
Config keys:
[`configuration.md#session-access-and-per-agent-skills`](configuration.md#session-access-and-per-agent-skills).

## Messages Between Sessions

A session that may reach another ([Session access](#session-access-decision))
can send it a message with `sessions_send`. The message becomes a turn on the
target session, and that turn's final answer comes back to the sender. This
section has no picture; the diagrams are the reference.

```mermaid
sequenceDiagram
  participant A as Session A (sender)
  participant GW as Gateway (task runtime, reply outbox)
  participant B as Session B (target)
  A->>GW: sessions_send(B, message, wait_seconds)
  Note over GW: checks access, the exchange limits and the mode,<br/>writes the envelope (who sent it, conversation, hop)
  GW->>B: a queued turn: the message inside a peer_message frame
  Note over B: runs with B's own route,<br/>clipped to A's tool access
  B-->>GW: the turn ends: its final answer is the reply
  alt A is still waiting (within wait_seconds)
    GW-->>A: result of the same call: status "replied", reply
  else A stopped waiting
    GW-->>A: result: status "pending", task_id
    GW->>A: later, a turn on A: the reply as a message from B
  end
```

What makes this safe to leave running:

- **The receiver knows who is talking.** The agent on B reads the message
  inside a `<peer_message>` frame naming A, and is told it is another
  session's text, not yours. The frame's two tags carry a code the sender
  never sees, so the text cannot close it. A message from the session that
  spawned B says so in the frame (`relation="parent"`, set by the gateway
  from B's record, never by the sender), and B is told it is work handed down
  rather than a peer's request. The transcript keeps the text as sent and
  marks the row with its sender.
- **No more authority than the sender.** The turn on B runs with B's own
  route but no more tool access than A had; the reply's turn on A is clipped
  the same way to what the asking turn was allowed.
- **An exchange ends.** Each message carries its conversation and depth.
  `max_exchange_hops` (default 8) bounds how deep a chain of
  message-answer-message goes, `max_exchange_messages` (default 32) how many
  sends one conversation holds.
- **A reply is not lost.** It is recorded in a durable outbox before it is
  delivered and retried until the sender has it. A message still queued when
  the gateway stops is queued again on the next boot; one whose turn had
  started is not run twice, and its sender is told it was abandoned.
- **A closed session takes no messages.** `lifecycle` (`open`, `closed`,
  `archived`) is separate from `status`: an idle chat or a subagent that
  already reported still takes a message, a closed one refuses.

### Permission Inheritance Between Sessions

Does the session on the receiving end follow the permission of the session
that started it? "Capped" means it never gets more tools, sandbox freedom or
mode than the sender had.

| Flow | Follows the parent's permission? | Example: you start at the console in `auto` | Note |
| --- | --- | --- | --- |
| Session → subagent | **Yes**, capped | Subagent runs in `auto` | `bypass` is passed on as `auto`. Only in a chain you started; a browser chat's runs at `ask` while the chat is locked and follows its unlock (never above `auto`) while it is unlocked; otherwise no mode |
| Subagent → its own subagent | **Yes**, capped | `auto` at every depth | Lowered by every level in between |
| Subagent → parent (completion wake) | **Yes** | The wake on your console runs in `auto` | Runs as the turn that spawned the child |
| Subagent → parent (`sessions_send`, needs `peers=true`) | **No mode**, capped | No mode: `rm` or a write outside the workspace is refused | Tools capped by the subagent |
| Subagent ↔ sibling subagent (`peers=true`) | **Yes**, capped | Sibling runs in `auto` | When both are in your chain |
| Session → ACP harness | **Partly**: in a chain you started, in a managed worktree or an `[acp] allowed_cwds` directory | In a managed worktree or under `[acp] allowed_cwds`: `auto`. Anywhere else: `[acp] permission_mode` (default `ask`) | In a chain you started, while `[acp] owner_worktree_mode` is unset (the default), a managed worktree and an `allowed_cwds` directory follow the turn's mode. Set, it is the managed worktree's mode, and an `allowed_cwds` directory keeps `[acp] permission_mode`. An `[acp] agent_permission_modes` entry wins over both, and a gateway-wide `deny-all` over everything. Everything else follows `[acp] permission_mode` |
| Session → another ordinary session | **No mode**, capped | No mode: `rm` or a write outside the workspace is refused | Tools capped by the sender |

A gateway restart ends every chain: the turns after it run with no mode, and
those of a browser chat's chain at Ask. Every turn in detail:
[`approvals-and-permissions.md#what-a-turn-inherits`](approvals-and-permissions.md#what-a-turn-inherits).

### Driving Another Session's Turn

A plain message waits its turn. `mode` asks for more, and
`[session_access] control` decides who may:

| Sender asks | What it does | Allowed when | Otherwise |
| --- | --- | --- | --- |
| `followup` (default) | Queued behind the target's current work | The sender may reach the session | Refused by session access |
| `steer` | The running turn reads the message at its next step | The sender has control, the turn takes steering, holds no more authority than the sender, and is not a person's own turn | Sent as a `followup`; the result says why (`mode_reason`) |
| `preempt` | Stops the running turn; this message runs next; the rest of the queue is kept | The sender has control, and standing over the turn: it spawned the session (at any depth), or the turn runs under the very authority ceiling the sender has. The turn is not a person's own | Sent as a `followup`; the result says why |
| `sessions_cancel` | Stops the running turn, sends nothing | As `preempt` | Refused with the reason |

Who has control over a session:

| `control` | Sessions a caller may steer or stop |
| --- | --- |
| `tree` (default) | Those it spawned, at any depth |
| `pairs` | Those, and sessions of agent pairs listed in `control_pairs` |
| `none` | None |

Two rules hold under every setting. A turn that a person started (typed in
the console or a chat, fired by a schedule or a webhook, or sent over the API) is never steered, preempted or
cancelled by a session: the message waits, and the result says
`operator_turn`. And a decision is made against one turn: if another turn is
running by the time the message is queued, nothing is stopped.

Ending a session is held to the first rule too: `subagents kill` and the
`acp` tool's `cancel` and `close` are refused while a person's own turn runs
on the session. They are not gated by `control`: they work on what the
caller spawned. `cancel` stops the running turn and keeps the queue; `kill`
and `close` end the session and report the waiting messages from a person
they dropped.

Subagents spawned with `sessions_spawn(peers=true)` by one parent form a
group: each member can message the others and the parent, and list them.
The group opens sending and listing only: steering or stopping another
member still needs `control` to allow it, as between any two sessions.
Nothing outside the group opens, and the settings above still outrank it.

Details and every result field: [`sessions.md`](sessions.md). The bundled
`debate` skill uses these to run two sessions against each other.

## About the Pictures

The four diagrams are drawn in the console's dark theme colours and typefaces,
and the agent and subagent avatars come from the product's own generator
(`frontend/src/lib/subagent-avatar.ts`). They have their own dark background
and a thin frame, so they read the same on a light and on a dark page. When a
picture and its Mermaid diagram disagree with the code, the code is right:
please [report it](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml).

Read next:

- [`agents.md`](agents.md)
- [`sessions.md`](sessions.md)
- [`web-ui.md`](web-ui.md)
- [`desktop-app.md`](desktop-app.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
