# ACP Coding Harnesses

AgentOS can hand coding work to an external coding agent (Claude Code,
Codex, Gemini CLI, Cursor, GitHub Copilot, OpenCode and 20 more) and get
the result back as a normal child session. It talks to each one over the
[Agent Client Protocol](https://agentclientprotocol.com) (ACP): AgentOS is
the ACP *client*, the harness runs as an ACP *agent* subprocess speaking
JSON-RPC over stdio.

This page is about handing a task to another agent. To run the AgentOS agent
itself on a Claude or ChatGPT subscription, with the CLI as its model and
AgentOS's own tools and approvals unchanged, see
[Subscription CLI providers](providers-and-models.md#subscription-cli-providers).

Compared with running `codex exec` or `claude -p` in a background shell,
the ACP route gives you:

- one structured event stream (text, tool calls, plans, usage) instead of
  scraped terminal text;
- harness permission prompts routed to the AgentOS approval queue (or
  answered by a policy you choose);
- resumable sessions, cancel, and a per-turn wall-clock limit;
- process leases, so no harness outlives the gateway;
- token and cost accounting on the child session (USD when the harness
  reports it; Claude Code does);
- a completion pushed back to the parent session with a `Stats:` line.

The design follows OpenClaw's `acpx` runtime (MIT); see
[`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).

## Quick start

```sh
agentos acp list                       # every harness and how it would launch
agentos acp doctor claude              # CLI on PATH? adapter installed?
agentos acp doctor claude --probe      # spawn it and run ACP initialize (30 s cap)
agentos acp run claude "Summarize this repo in five bullets" --cwd ~/code/app
```

`agentos acp run` needs no gateway: it starts the harness on this machine,
sends one prompt, streams the reply and prints a stats line. From a chat,
ask the agent to delegate instead ("have Claude Code fix the failing test in
~/code/app"); it calls `sessions_spawn` with `runtime="acp"`.

`agentos acp run` is for your own terminal. Inside an agent session (an
agent's shell, a scheduled job or its script, another harness) it exits 1 with
`ACP_AGENT_SESSION`: the harness would run with none of the limits the gateway
puts on that agent. There, use `sessions_spawn(runtime="acp")`; a scheduled job
needs your [grant](#scheduled-jobs).

## Supported harnesses

`id` is what you pass to `--agent` / `acp_agent`. Aliases such as
`claude-code`, `gemini-cli`, `github-copilot`, `cursor-agent`,
`factory-droid`, `kilo`, `kimi-cli`, `kiro-cli`, `qwen-code` and `grok`
resolve to the same ids.

| id | Harness | Default launch | Needs on PATH |
| --- | --- | --- | --- |
| `claude` | [Claude Code](https://claude.ai/code) | `npx -y @agentclientprotocol/claude-agent-acp@^0.91.0` (or `claude-agent-acp` when installed) | `claude` |
| `codex` | [Codex CLI](https://developers.openai.com/codex/cli) | `npx -y @agentclientprotocol/codex-acp@^2.2.2` (or `codex-acp`) | `codex` |
| `gemini` | [Gemini CLI](https://github.com/google-gemini/gemini-cli) | `gemini --acp` | `gemini` |
| `cursor` | [Cursor CLI](https://cursor.com/docs/cli/acp) | `cursor-agent acp` | `cursor-agent` |
| `copilot` | [GitHub Copilot CLI](https://docs.github.com/en/copilot/concepts/agents/copilot-cli/about-copilot-cli) | `copilot --acp --stdio` | `copilot` |
| `opencode` | [OpenCode](https://opencode.ai) | `npx -y opencode-ai acp` (or `opencode acp`) | - |
| `pi` | [Pi Coding Agent](https://github.com/earendil-works/pi) | `npx pi-acp@^0.0.33` (or `pi-acp`) | `pi` |
| `droid` | [Factory Droid](https://www.factory.ai) | `droid exec --output-format acp` | `droid` |
| `grok-build` | [Grok Build](https://docs.x.ai/build/overview) | `grok agent stdio` | `grok` |
| `iflow` | [iFlow CLI](https://github.com/iflow-ai/iflow-cli) | `iflow --experimental-acp` | `iflow` |
| `junie` | [Junie](https://github.com/openclaw/acpx/blob/main/agents/Junie.md) | `junie --acp=true` | `junie` |
| `kilocode` | [Kilo Code](https://kilocode.ai) | `npx -y @kilocode/cli acp` (or `kilo acp`) | - |
| `kimi` | [Kimi CLI](https://github.com/MoonshotAI/kimi-cli) | `kimi acp` | `kimi` |
| `kiro` | [Kiro CLI](https://kiro.dev) | `kiro-cli-chat acp` | `kiro-cli-chat` |
| `mcode` | MiniMax Code | `mcode acp` | `mcode` |
| `mux` | [Mux](https://mux.coder.com) | `npx -y mux@^0.28.0 acp` | - |
| `pool` | Poolside | `pool acp` | `pool` |
| `qoder` | [Qoder CLI](https://docs.qoder.com/cli/acp) | `qodercli --acp` | `qodercli` |
| `qwen` | [Qwen Code](https://github.com/QwenLM/qwen-code) | `qwen --acp` | `qwen` |
| `trae` | [Trae CLI](https://docs.trae.cn/cli) | `traecli acp serve` | `traecli` |
| `zeroclaw` | ZeroClaw | `zeroclaw acp` | `zeroclaw` |
| `devin` | [Devin](https://github.com/openclaw/acpx/blob/main/agents/Devin.md) | `devin acp` | `devin` |
| `fx` | [fx](https://github.com/openclaw/acpx/blob/main/agents/Fx.md) | `fx acp` | `fx` |
| `fast-agent` | [fast-agent](https://fast-agent.ai) | `uvx fast-agent-mcp acp` | `uvx` |
| `antigravity` | [Google Antigravity](https://github.com/openclaw/acpx/blob/main/agents/Antigravity.md) | `agy_acp_server.par` (`--uid=` on Linux, `.exe` on Windows) | the same binary |
| `openclaw` | [OpenClaw ACP bridge](https://github.com/openclaw/acpx/blob/main/agents/OpenClaw.md) | `openclaw acp` | `openclaw` |

Launch order: an `[acp.agents.<id>]` override wins, then an installed
adapter binary on `PATH`, then the zero-install `npx` / `uvx` form.
`agentos acp list` shows which one each id would use (`override`,
`installed`, `package-exec`) and which required CLIs are missing.

## Setup per harness

AgentOS never signs in for a harness. Install its CLI and log in once, as
the same OS user that runs the gateway; the harness keeps its own
credentials and billing.

- **Claude Code**: `npm install -g @anthropic-ai/claude-code`, then run
  `claude` once and log in (subscription OAuth), or export
  `ANTHROPIC_API_KEY`. Optional: `npm install -g
  @agentclientprotocol/claude-agent-acp` to skip the first-run download.
  Reports USD cost per turn.
- **Codex**: `npm install -g @openai/codex`, then `codex login` (ChatGPT
  plan) or export `OPENAI_API_KEY`. Optional: `npm install -g
  @agentclientprotocol/codex-acp`. With `isolate_codex_home = true`
  (default) the harness gets its own `CODEX_HOME` under
  `<state>/acp/codex-home/`: your `~/.codex/auth.json` is copied in, the
  session directory is marked trusted, and only `model`, `model_provider`,
  `model_reasoning_effort`, `sandbox_mode` and `[model_providers.*]` are
  inherited from your `~/.codex/config.toml`. Session modes:
  `read-only`, `workspace-write`, `full-access`. Codex reports tokens, not
  USD.
- **Gemini CLI**: `npm install -g @google/gemini-cli`, run `gemini` once to
  log in, or export `GEMINI_API_KEY`.
- **Cursor**: install the Cursor CLI and run `cursor-agent login`. If your
  install exposes ACP as `agent acp`, set an override (below).
- **GitHub Copilot**: `npm install -g @github/copilot`, then `copilot
  login`. Usage counts against your Copilot plan.
- **Everything else**: install the CLI from the link in the table, sign in
  with its own login command, then check with `agentos acp doctor <id>
  --probe`.

Credentials the harness reads from the environment (`ANTHROPIC_API_KEY`,
`OPENAI_API_KEY`, `GEMINI_API_KEY`, its OAuth files) pass through to it.
AgentOS's own secrets do not: every harness environment is scrubbed of
`AGENTOS_*`, gateway tokens, channel bot tokens and anything named
`*_TOKEN`, `*_SECRET` or `*_PASSWORD`. Add what a harness needs with
`[acp.agents.<id>] env`.

## Using it from a chat

The main agent delegates with `sessions_spawn`:

```json
{
  "task": "Fix the failing test in tests/test_api.py and run pytest.",
  "runtime": "acp",
  "acp_agent": "claude",
  "cwd": "/path/to/app",
  "mode": "oneshot"
}
```

| Parameter | Meaning |
| --- | --- |
| `runtime` | `"acp"` routes to a harness; the default `"subagent"` is an in-process AgentOS agent. |
| `acp_agent` | Harness id (default `[acp] default_agent`). Must be in `allowed_agents`. |
| `cwd` | Working directory (default: the agent workspace). Must be inside the workspace, a managed worktree or an `[acp] allowed_cwds` entry; see [Working directory](#working-directory). |
| `mode` | `oneshot` (default for spawn): the harness process exits after each turn, and a follow-up resumes the same harness session in a new process. `persistent`: the process stays up between turns. |
| `harness_mode` | ACP session mode id the harness advertises (`read-only`, `plan`, ...). A mode that may stop the harness asking (Claude Code `acceptEdits` / `bypassPermissions`, Codex `full-access`, Gemini `autoEdit` / `yolo`, or any mode not known to keep its prompts) is refused with `ACP_HARNESS_MODE_NOT_ALLOWED` unless the session runs under `approve-all`; see [Permission modes](#permission-modes). |
| `permission_mode` | A stricter mode than the configured one for this harness (`auto`, `approve-reads`, `ask`, `deny-all`); a looser one is refused with `ACP_PERMISSION_MODE_NOT_ALLOWED`, since only you can loosen it. |
| `resume_session_id` | Carry a closed child's harness conversation (its `acp_session_id`) into a new child. A finished or stopped child is continued with `sessions_send` to its key instead; a session key passed here is refused with that advice. |
| `worktree`, `worktree_name`, `worktree_base_ref` | Run in a managed git worktree under `<state>/acp/worktrees/` instead of the checkout itself. The repository may ask for files and a setup command in it; see [Preparing a worktree](#preparing-a-worktree). |
| `forward_attachments` | The files attached to the message the spawning turn answers (images, documents the user sent) go with the task. Default `true` in a chain you started yourself (console, desktop, CLI, your own direct message, and the subagents they start); default `false` for any other turn (a channel contact, an API or hook caller, an agent's connection, a scheduled job), where `true` is refused while the message has files: the agent names the files it wants in `attachments` instead. Images are sent inline as ACP image blocks; any other file is copied under `<media>/acp-attachments/<session id>/<sha256>/<name>` and sent as a `resource_link` the harness reads. Those copies belong to the harness session and are deleted with it (`sessions.delete`). `false` keeps the files back. |
| `attachments` | Paths of more files to send with the task (relative paths are read from the agent workspace), at most 10 in all and 60 MB per spawn (with the forwarded files). A missing or protected path refuses the spawn. An image up to 10 MB is read when you spawn, after the same checks, and that copy (kept as a private file in the harness session's directory until its turn reads it, then deleted; deleted too if the spawn is stopped before its turn) is what the harness gets, whatever happens to the file later; only a regular file is read, never a link, FIFO or device; a larger image, and any other file, goes as a `resource_link` the harness opens with its own permissions. Spawns that have not started yet hold at most 256 MB of such copies across the gateway; a spawn past that is refused until earlier ones start (when spawns made at the same moment race for the last room, the one that loses starts anyway, and its harness gets `[attachment not sent: <name>]` in place of that image). A copy whose spawn is stopped while it is being written is deleted once the write ends. The copies live under `<media>/acp-attachments/<session id>/spawn/`; the cap is counted in memory, so after a crash the gateway deletes any copies left there when it starts (only files with snapshot names; anything else in that folder is left alone). Do not point two gateways at one explicit media root: each gateway's boot sweep deletes the other's queued copies there, so give every gateway its own media root. |
| `setup_approval_id` | With `worktree`: the approval of the repository's setup command, after a spawn returned `approval_required` for it. Pass the same `worktree_name` too. |

A harness runs on the host with its own shell and file tools, so a turn
that AgentOS confines cannot start one or drive one (`sessions_send`,
`subagents steer`): a turn whose commands run under the sandbox (sandbox on
and no elevation), one with workspace lockdown or
`workspace_write_deny_globs`, one started by a turn that had any of these,
and one whose tool policy withholds `exec_command` or `write_file`. The spawn
fails with `reason: sandboxed_requester` (or `restricted_requester`). Your own
Web or CLI session runs elevated (`bypass`) by default and is not affected.
A subagent's spawn follows [Subagents and teams](#subagents-and-teams).
See [Delegated Work and Caller Authority](tools-and-sandbox.md#delegated-work-and-caller-authority).

The files copied for a harness session under `<media>/acp-attachments/` are
deleted whenever AgentOS removes that session: with `sessions.delete`, or when
old sessions are pruned or reaped. A copy that cannot be deleted (a file still
open on Windows) is logged and does not stop the removal. Resetting the session
keeps its copies, because the harness goes on with the same conversation, which
still links to them; they go when the session is removed.

Gateways may share one media root. The copies of images a spawn has not used
yet carry the mark of their gateway (its state directory and host), and a
gateway that starts deletes only its own from before.

The child session key looks like `agent:main:acp:1a2b3c4d`. After spawning,
the agent calls `sessions_yield`; the harness's final answer comes back to
the parent as a completion message with a stats line such as
`Stats: runtime 5m12s • tokens 48210 (in 45100 / out 3110) • cost $0.4120`.
The completion (the live `session.event.subagent_completion` event and the
parent's system message) also carries `runtime: "acp"`, `acp_agent`,
`acp_agent_name`, `cwd`, `mode`, `harness_mode` and a structured `usage`
object (`duration_ms`, `input_tokens`, `output_tokens`, `total_tokens`,
`cost_usd`, `tool_calls`; `null` when the harness did not report a value).
Other subagent completions carry `runtime: "subagent"`. The completion's
`result.text` is the harness's final answer: the text runs of the turn (split
by tool calls) from the last substantial one (at least 40 characters and half
the longest run) to the end, so interim "Now reading X." lines are dropped
and a report followed by a tool call and a closing remark is kept; the whole
text when no run qualifies. The child transcript keeps everything, with text
runs separated by a tool call as separate paragraphs. `result.text` holds
up to 12,000 characters and `result.full_chars` the answer's whole length;
when it was cut, the parent's wake says so ("The answer was cut at 12,000 of
17,116 characters; read the rest with sessions_history(session_key=...,
answer_offset=12000) - do not redo the work.") and
`sessions_history(session_key, answer_offset=N)` returns the rest of that same
answer in pages of up to 3,900 characters (sized so a page reaches the model
whole, now and in later turns) with a `next_offset`. Otherwise
`sessions_history` on an ACP child clips each tool input and result to 500
characters (`[…N chars]`) so the harness's own text is not lost to
truncation.

When the user stops a run (the card or bar Stop, `acp.cancel`, `acp close`,
the child chat's Stop), the completion carries `stopped_by: "user"`, a
`terminal_message` for the parent that its wake shows as well ("The user
stopped this Claude Code run after N tool calls (m:ss). Do not restart it;
tell the user what was done so far and ask how to continue.") and a
`user_message` for the chat ("You stopped this Claude Code run after N tool
calls (m:ss)."). When the parent stops its own child (`subagents kill`), the
completion says `stopped_by: "agent"` ("Stopped by the agent after ...") and
is recorded in the parent transcript without waking the parent, which
already answered in the turn that stopped it. A parent's `steer` replaces the
turn and is not reported as a stop. The stopped turn's `last_turn` carries
`stopped_by` and a `summary` ("Stopped by you after 3 tool calls (0:18).")
instead of an error text.

To continue a child, `sessions_send` to its key: `followup` queues the text
as the next turn, `steer` cancels the running turn and sends the new text.
This works for a finished `oneshot` child too: the harness starts again
with the recorded ACP session (`session/load`) and closes after the turn.
If the harness cannot resume it, a fresh harness session starts in the
same `cwd` and the turn's text begins with "Started a new `<harness>`
session; the previous context could not be resumed." The user can also
type into the child session directly; those turns are not announced to the
parent. Only a session you closed (`acp.close`, `agentos acp
close`, `subagents kill`) refuses new turns; the refusal is logged
(`acp.dispatch.turn_refused`), written to the child transcript as an
`Error:` row for the person reading it ("This Claude Code session has
ended. Start a new chat to continue.") and sent as the normal `error` event,
whose `error_message` carries the agent-facing detail (spawn a new one,
`resume_session_id=...`). A follow-up reaches the harness inside a
`<peer_message from="<sender's session>" ...>` frame, whoever sent it; the
frame of the session that spawned the harness also carries
`relation="parent"`, so the harness can tell its parent's next task from
another session's message (see
[Sessions](sessions.md#steering-and-stopping-another-session)). `subagents` lists ACP
children with `runtime: "acp"`, `acp_idle` (finished, takes follow-ups) and
`acp_closed`; `kill` cancels and closes one. `subagents` is a deferred tool:
spawning a harness loads it (otherwise one `tool_search` does). `acp.cancel` and
`acp.close` refuse a key that is not an existing ACP session.

The `acp` tool (not exposed by default: offered only where a tool policy
allows it) offers `agents`, `sessions`, `status`, `cancel`, `close`,
`set_mode`, `set_model` and `doctor`. A subagent has it, and `subagents`, only
in a chain you started yourself, and then only for the harness sessions its own
chain started (see [Subagents and teams](#subagents-and-teams)).

## Working directory

With the default `[acp] allowed_cwds = []`, a harness may run in the agent
workspace and in managed worktrees (`worktree: true`), nowhere else.

- Read-only work (a review, a summary, an investigation) may run in the
  agent workspace when the spawn uses a read-only `harness_mode` (`plan`
  for Claude Code, `read-only` for Codex).
- Work that writes files belongs in the project's own checkout: add it to
  `allowed_cwds`, or spawn with `worktree: true` from a repository that is
  already allowed.
- A team member's own workspace is its role folder, not your project. In a
  chain you started (and in a scheduled job you granted harnesses), a subagent
  may spawn with `worktree: true` on the workspace of the agent that started
  the chain: the harness gets a managed worktree of that repository. `cwd` may
  name it or be omitted (it is the default when the member's own folder is not
  a git checkout). Without `worktree: true` that path is refused
  (`ACP_WORKTREE_REQUIRED`): the harness never works in your checkout itself.
  Any other directory still needs `allowed_cwds`.
- A worktree is cut from the directory's own repository. When the workspace
  (or the `cwd`) is only a folder inside a larger checkout whose top is outside
  the workspace, your project and `allowed_cwds` (a monorepo, a dotfiles
  repository in your home directory), the spawn is refused with
  `ACP_WORKTREE_REPO_OUTSIDE` and the parent repository is not checked out. Run
  `git init` in the workspace, or add the repository's top to `allowed_cwds`.
- A refused `cwd` fails the spawn with `ACP_CWD_NOT_ALLOWED`. The error
  tells the agent to check its guess first (a folder named in the task
  usually lives in the agent workspace) and, if the task really targets that
  directory, gives the exact commands that allow it (the list is replaced as
  a whole, so keep the entries you already have). `config set` writes the
  gateway's config file and prints its path; `allowed_cwds` is owner-only, so
  a running gateway applies it once you run `config reload` from your own
  terminal:

```sh
agentos config set acp.allowed_cwds '["~/Code/my-app"]'
agentos config reload
```

## Preparing a worktree

A fresh worktree holds only tracked files: no `.env`, no installed
dependencies. A repository can ask for both in `.agentos/worktree.toml`, read
from the repository's main checkout (the one `git clone` or `git init` made):
never from the new worktree, and never from another worktree, even when the
new one is cut from a managed worktree (`cwd` inside it). The files to copy and
the `.gitignore` that decides what is ignored come from the main checkout too.

The main checkout is found on disk, never from git config or a `.git` file
(any worktree of the repository can rewrite both): it is the nearest directory
at or above `cwd` that holds a real `.git` directory, and that directory must
be the repository's own git directory. A managed worktree is looked up from the
main checkout recorded when it was cut. A `cwd` whose repository has
`core.worktree` pointing somewhere `cwd` is not (into the git directory, say)
is refused with `ACP_WORKTREE_FAILED`. A worktree of a bare repository has no
main checkout, so a `.agentos/worktree.toml` or `.worktreeinclude` there fails
the spawn with `ACP_WORKTREE_PREP_FAILED`. The worktree is still made,
unprepared, and the spawn result says why (`worktree.preparation_skipped`) when
the main checkout cannot be found or lies outside the workspace, the project
and `allowed_cwds`. It cannot be found for a linked worktree that is not inside
its main checkout, a submodule (its git directory sits under the
superproject's) or a repository made with `git init --separate-git-dir`.

```toml
include = [".env", "config/local.json"]   # copied into each new worktree
shared_dirs = ["node_modules"]             # linked to the checkout's directory
setup = "npm ci --prefer-offline"          # run in the worktree before the harness starts
setup_timeout_s = 600                      # 1-3600, default 600
```

A plain `.worktreeinclude` file at the repository root works too: one path per
line, blank lines and lines starting with `#` skipped. Its paths are added to
`include`.

- **Strict.** Paths are literal and relative to the repository root (no
  globs, no `..`, nothing under `.git`); an unknown key, a wrong type or a file
  over 64 KiB fails the spawn with `ACP_WORKTREE_CONFIG_INVALID`. Neither file
  may be a symlink or reached through one (a `.agentos` directory linked
  elsewhere, into `.git` say, is refused too).
- **Only ignored files.** Every `include` and `shared_dirs` path must exist in
  the checkout, be ignored by git there and not be tracked, and no part of it
  may be a symlink (a path that leads outside the repository is refused).
  Symlinks inside a copied directory are skipped. A copy or link that would
  show up as a change in the worktree is refused too: ignore a shared
  directory without a trailing slash (`/node_modules`, not `node_modules/`),
  because the link is not a directory to git. Anything else fails the spawn
  with `ACP_WORKTREE_PREP_FAILED`, and the worktree is removed.
- **Copies.** `include` copies at most 50 MiB in all, counted as the bytes
  copied. Each file is opened without following a symlink anywhere on its
  path, so a file or directory replaced by a link after the checks is refused,
  never copied as a link or followed. A copy whose name looks
  like a secret (`.env*`, `*.pem`, `*.key`, `id_*`, names with `secret`,
  `credential` or `token`, `.npmrc`, `.netrc`, `.pypirc`) gets mode 0600. The
  copies live in the worktree, under `<state>/acp/worktrees/`, and are deleted
  with it.
- **Shared directories** are symlinks to the checkout's own directory: what
  the harness writes there (an install, a cleanup) lands in your checkout.
- **The setup command always asks you.** The repository wrote it, not the
  agent, so the permission table's "ordinary commands run unasked" does not
  apply: under Ask, Auto and a turn you did not start the `sessions_spawn`
  call raises an approval (tool `worktree_setup`), and neither Auto's judge
  nor a remembered approval answers it. The card says the command comes from
  the repository and names the repository, the base ref and the commit the
  worktree was cut at, and lists the `include` files copied in and the
  `shared_dirs` linked; the approval holds only for that command, worktree,
  commit and the bytes copied (a changed `.env` or `.npmrc` needs a new
  approval). A shared directory is a link to your checkout's live
  directory, so its contents are not part of the approval. The card offers only allow once or deny: an "always allow" or
  a mode switch sent for it is ignored, so approving it never lets the
  agent's own `exec_command` run the same text unasked. Only Bypass mode, the approval queue's own `auto-approve`
  setting, or a scheduled job whose harness grant is `approve-all` run it
  without a prompt (a job with any other grant is refused). The exec checks
  apply in every case: the denylist, protected paths, a sandboxed turn's
  requirement, workspace lockdown and write-deny refuse it with
  `ACP_WORKTREE_SETUP_REFUSED`, and so does a turn nobody can answer. When the
  approval is still open, the spawn returns `approval_required` and keeps no
  worktree; once you approve, the agent spawns again with the same
  `worktree_name` and `setup_approval_id`.
- **How it runs.** Once, in the worktree, in a shell, at the start of the
  child's first turn and before the harness starts. Like any approved
  `exec_command`, an approved setup command runs on the host, outside the exec
  sandbox, as the gateway's user. AgentOS's provider credentials are removed
  from its environment, and it gets no gateway agent token: it cannot act on
  the gateway as the requesting agent. When it ends, everything it left in
  its process group is killed, success included, so a watcher it left in the
  background does not outlive it (a process that leaves the group, with
  `setsid` or a daemon's double fork, is not reached). A non-zero exit, a timeout or
  an interruption fails that turn and every later one with
  `ACP_WORKTREE_SETUP_FAILED` and the last 40 lines of its output; the
  harness never starts in a half-prepared worktree.
- The worktree's metadata (`<name>.json` beside it) and the completion's
  worktree report record what was copied and linked and how the setup ended
  (`prepared=copied .env; shared node_modules; setup ok`).

## Permission modes

Harnesses ask before they edit files or run commands. `[acp]
permission_mode` decides who answers:

| Mode | Behaviour |
| --- | --- |
| `ask` (default) | The prompt goes to the approval queue (namespace `acp`) and shows up in the Web UI / desktop / CLI approvals like any other approval. No answer within `approval_timeout_s` = rejected. |
| `approve-reads` | Reads, searches, fetches and thinking are allowed; anything else follows the `ask` path. |
| `auto` | Everything is allowed except a command that cannot be taken back, which follows the `ask` path: the commands a turn's own shell asks about in [Auto](approvals-and-permissions.md#what-auto-asks-about) (`rm`, a force push, `git reset --hard`, `curl ... \| sh`, SQL that drops data, a command too long to read, ...), and the harness changing its own session mode. With nobody to ask, that one command is rejected and the harness goes on. |
| `approve-all` | Everything is allowed. Only this mode (and `auto`, for a prompt that is not a command) may answer "always allow". |
| `deny-all` | Everything is rejected; the harness continues without the tool. |

`[acp] permission_mode` is gateway-wide. An agent can have its own mode in
`[acp] agent_permission_modes`, used for every harness that agent spawns (see
[Subagents and teams](#subagents-and-teams)). A gateway-wide `deny-all` overrides
every agent's entry: it is the stop for all harnesses.

**A managed worktree or an `allowed_cwds` directory, for work you started.** A
harness that runs in a managed worktree (`worktree: true`, or a `cwd` in a
worktree the gateway created and recorded under `<state>/acp/worktrees/`; any
other directory there keeps `permission_mode`) for a
chain you started yourself, at the console or in your own direct message, runs
under `[acp] owner_worktree_mode` instead. That key is unset by default and
then follows the [permission mode](approvals-and-permissions.md) of the turn
itself, and so does such a chain's harness whose `cwd` is under a directory
you listed in `[acp] allowed_cwds`:

| The turn's `permissions.mode` | A harness of a chain you started, in a managed worktree or an `allowed_cwds` directory |
| --- | --- |
| Ask | No exemption: `permission_mode` (`ask` by default), so each edit and command comes to you. |
| Auto | `auto`: its edits and commands do not stop to ask, except a command that cannot be taken back, which comes to you. |
| Bypass | `approve-all`. |

Following the turn never makes a harness stricter than `permission_mode`
itself: with `permission_mode = "approve-all"` it is `approve-all` under Auto
too.

The mode is worked out from the turn every time it is read (at spawn, and at
the start of every later turn of the session) and is never written to the
config file, a job or the session row, so `/permissions ask` reaches a running
harness session on its next turn and switching back to Auto lifts it again.
When the harness reports back, the turn that wakes your console session is
part of the chain you started, so a follow-up your agent sends the harness
from it follows the same mode as the spawn did. The same holds for a
follow-up sent from a reply to a request your console turn made and from a
turn of a goal you set at the console
([What a turn inherits](approvals-and-permissions.md#what-a-turn-inherits)).
The turn's mode is its own after its caps: your direct message is never above
Auto, and a subagent never above what the chain's first turn had. In order,
the mode of such a harness is a gateway-wide `deny-all`, else the agent's
`agent_permission_modes` entry, else an `owner_worktree_mode` you set (`"ask"`
to get a prompt per edit and command under every mode, `"approve-all"` to
never be asked, Ask included), else the table above. An `owner_worktree_mode`
you set is about managed worktrees only: `allowed_cwds` directories then go
back to `permission_mode`. A directory counts while it is on the list: take it
off and the session's next turn is back on `permission_mode`. A harness in the
live workspace keeps `permission_mode` under every permission mode, Bypass
included, and so does every harness of a chain you did not start: the turn's
mode never loosens those; set `permission_mode` or an `agent_permission_modes`
entry yourself (`"auto"` to be asked only about commands that cannot be taken
back). `auto` reads the command the harness is about to run, with the same
list the turn's own shell uses; it does not see inside a script the harness
wrote and then runs, and it does not check where an edit lands. The rule is applied to each turn, from that turn's own sender:
a turn anyone else sends to such a session (an agent's connection or an API
request through `sessions.send` / `chat.send`, another chain's `sessions_send`,
a wake, a turn resumed after a restart) runs under `permission_mode`, whoever
started the session, and your own next follow-up follows your mode again. A
queued turn keeps the sender that queued it: messages from other sessions that
arrive before it starts change neither its mode nor who its prompts name, and
what you type into the session yourself is asked as yours. The
worktree decides where the harness starts and keeps its
edits off your checkout; it is not a sandbox: an `approve-all` harness has the
host shell.

**The repository's git directory.** A managed worktree shares its
repository's git directory (the main checkout's `.git`: `config`, `info/`,
`hooks/`, `worktrees/`), and a harness can write it from its worktree like any
other file. git runs commands its config names: hooks, filter drivers
(`filter.<name>.smudge`, `clean`, `process`), diff drivers and the fsmonitor.
So write access to the repository's git directory amounts to code execution on
the host the next time git runs there, your own `git status` included. The real
boundary is the harness's sandbox: one that keeps `config`, `config.worktree`,
`info/` and `hooks/` read-only. The gateway's own git calls (cutting a
worktree, the report after each turn, eviction and removal) switch off what
they know of: no hooks, no fsmonitor, every configured filter emptied, no external
diff or textconv, no submodule recursion, no fetch of a missing object from a
promisor remote. Checkout, status and diff use a private Git directory with
the worktree's index and object store. Repository config and local ignore
files in `.git/info` do not apply to those commands. Status and diff still
read a tracked file that a sparse checkout left out, or that carries a
skip-worktree bit, when it is on disk, so an edit to it counts as a change;
they do not rewrite the worktree's index. Unless you request forced removal,
the gateway keeps worktrees with changed or untracked files, staged gitlink
changes, checked-out submodules, or a file or symlink replacing a submodule
directory. Automatic eviction uses the same checks. The gateway then runs
`git worktree remove --force` so Git's own status check never runs in the
worktree. No other gateway call converts files, so a filter added while one
runs is not used. Hooks named in the config
(`hook.<name>.command`, Git 2.54 and later) are read right before each call
and switched off by name. Cutting a worktree and deleting its branch update
refs, which runs hooks, so these calls use a copy of the config without them,
and a hook added in that moment does not run. This needs symlinks: on a
Windows account that cannot make them, such a hook can still run. When the names cannot be read, or one cannot be
switched off (it holds `=`, a line break or bytes that are not valid UTF-8),
the gateway runs
no git there: the spawn fails with `ACP_WORKTREE_GIT_CONFIG_REFUSED`, and the
completion's worktree report says its changes were not read (`notice=`).
Because every filter is switched off, Git LFS included, LFS files arrive in a
new worktree as pointers: run `git lfs pull` in it when the work needs them.

**Harness modes.** A harness has session modes of its own, and some stop it
asking at all: Claude Code `bypassPermissions` (and `acceptEdits` for edits),
Codex `full-access`, Gemini `yolo` / `autoEdit`. Its edits and commands then never
reach the AgentOS permission mode. So a `harness_mode` on `sessions_spawn`, an
`acp set_mode` and an `acp set_model option=mode|permissions` may only pick a mode
AgentOS knows keeps the harness's prompts (Claude Code and Gemini `default` /
`plan`, Codex `read-only`) unless the session runs under `approve-all`, where
nothing asks anyway (`auto` is not enough: it needs the harness's prompts to
read each command, so in a chain you started under Auto leave `harness_mode`
unset). Any other mode, including one AgentOS does not know, is
refused with `ACP_HARNESS_MODE_NOT_ALLOWED`. A session left in such a mode stops
at its next turn when its mode is no longer `approve-all`.

Answering an `ask` prompt with **Always allow** skips later prompts of the
same kind in that harness session. For commands the grant covers one
program and subcommand: Always allow on `git log --oneline` covers
`git log -p` but not `git status`. The program is matched by the
absolute path it resolves to on the gateway's `PATH`, so `/tmp/x/git push`
or `./git push` still asks. These commands always ask, even after Always
allow:

- anything with `;`, `&`, `|`, `<`, `>`, `$`, a backtick, `(`, `)`, `{`, `}`,
  `\` or a line break, quoted or not (chaining, pipes, redirection,
  substitution, expansion);
- a `VAR=value` prefix, a relative program path, or a program that does not
  resolve;
- shells and wrappers that run another command (`bash`, `sh`, `env`,
  `sudo`, `xargs`, `eval`, `nohup`, `timeout`, ...). `bash -lc '<command>'`
  is matched by the one command inside;
- programs that delete data or run whatever code they are handed, under any
  arguments: `rm`, `rmdir`, `unlink`, `dd`, `mkfs*`, `shred`, `truncate`;
  interpreters (`python`, `python3*`, `py`, `node`, `deno`, `bun`, `ruby`,
  `perl`, `php`, ...); every shell (`sh`, `bash`, `zsh`, `fish`, `dash`,
  `pwsh`, `powershell`, `cmd`, ...); package runners and build tools that run
  a file the harness can edit (`uvx`, `npx`, `make`, `just`); `docker`,
  `podman`, `kubectl`, `curl`, `wget`;
- subcommands that run a package or script, or publish or discard work,
  wherever they appear in the command (`uv --quiet run` counts): `uv run`,
  `uv tool run`, `pipx run`, `poetry`/`pdm`/`hatch`/`pixi`/`conda run`,
  `npm exec`/`run`/`test`/`start`, `pnpm dlx`/`exec`/`run`, `yarn dlx`/
  `exec`/`run`, `cargo run`, `go run`/`generate`, `git push`, `reset`,
  `clean`, `checkout` (a path checkout discards changes; `git switch` stays
  rememberable), `restore`, `rm`, `stash drop`/`clear`, `switch -f`, and `git
  -c`/`--config-env`/`--exec-path`;
- `chmod`, `chown` or `chgrp` with `-R`/`--recursive`, and `find` with
  `-delete`, `-exec`, `-execdir`, `-ok` or `-fprint*`;
- a command that does not parse (an unbalanced quote).

The program is recognised by its file name, lower-cased and without an
`.exe`, `.cmd`, `.bat`, `.ps1` or `.com` suffix, and by the name of the file a
link points to, so `C:/Tools/Python.EXE`, `npx.cmd` and a link named `ls` to
`python3` all ask. A grant remembered before this rule never answers one of
these prompts.

Answering an `ask` or `approve-reads` prompt with **Allow and switch to Auto**
allows that call and runs the rest of that harness turn under `auto` (the
table above): its later edits and ordinary commands no longer ask, the
compound commands Always allow cannot remember included, and a command that
cannot be taken back still comes to you. It switches that one harness session,
never the permission mode of the chat that shows the prompt, and it ends with
the turn: the session's next turn starts under the mode its own route gives
it. The answer is not offered, and changes nothing if a client sends it
anyway, on a prompt of a turn already under `auto`, of a locked browser chat's
harness (only unlocking the chat lifts that), or of a scheduled job's harness
(the job's mode is fixed).

With `ask` and nobody able to answer (cron, unattended runs),
`non_interactive_permissions = "fail"` fails the turn with
`ACP_PERMISSION_PROMPT_UNAVAILABLE`; `"deny"` rejects and lets the harness
carry on. Harness questions (ACP elicitation: Claude Code's `AskUserQuestion`,
Codex's `request_user_input`, an OpenCode form) go to the same queue under
`acp_elicitation`; they are declined after 15 minutes. The web console's
approval card and the desktop app's approval dialog show them as a form
(choices, yes/no, text, numbers, a hidden field for a secret) with **Send
answer** and **Decline**, and a browser step as its link with **Continue**;
the answers go back with the approval as `payload: {"content": {...}}`.
Approving without an answer to a required question declines it.

`agentos acp run` has no approval surface: it uses `approve-reads` with
reject-instead-of-ask, unless you pass `--permissions approve-all` or
`--permissions deny-all`. It declines harness questions.

Never give `approve-all` to a harness working on a branch or pull request
you have not read: a hostile repository can instruct the harness to run
anything.

## Sessions, resume and cancel

- Each harness session has a record in `<state>/acp/sessions/<record_id>.json`.
  A record is reused only when the harness id, working directory and
  launch command all match.
- Resume uses ACP `session/load` when the harness supports it, otherwise a
  new harness session starts. If resuming fails, AgentOS retries once
  fresh, then reports `ACP_SESSION_INIT_FAILED`.
- `persistent` sessions keep the harness process alive between turns until
  closed, cancelled or the gateway stops, or until it has been idle for
  `[acp] persistent_idle_s` (default 1800 s; 0 = never). An idle process is
  stopped only when the harness advertises `loadSession` and no turn is
  queued or running, no message is owed to it (a reply or its children's
  wake, written and not handed over yet), no permission prompt or question
  is open and no child it started is still running; the session stays (`idle`) and its next turn
  starts the harness again and reloads the conversation with `session/load`.
  Stopping the harness ends the background processes it started too (a dev
  server or watcher it left running in its own shell): only the conversation
  is reloaded, so the next turn starts them again if it needs them. Set
  `persistent_idle_s = 0` for a harness whose background processes must keep
  running between turns.
  `oneshot` sessions stop the process after every turn and stay resumable
  (`idle`) until you close them.
- A turn that has to resume (a oneshot follow-up, a persistent session
  after a gateway restart) but gets a fresh harness session instead starts
  its text with a one-line notice that the previous context was lost.
- Cancel sends ACP `session/cancel`, waits 2 s, then stops the process
  group (SIGTERM, SIGKILL 750 ms later). A stopped turn keeps what it did
  in the child transcript (tool calls and any text) followed by a
  "Cancelled after N tool calls (m:ss)." row; its duration, tool calls and
  cost (when reported) still reach `last_turn` and the completion.
- Cost: Claude Code reports a running total per ACP session, and a resumed
  session may carry it over. AgentOS keys its baseline by ACP session id, so
  each turn is charged only its increase; a reading below the baseline (the
  total restarted) is charged as it is.
- One harness turn keeps up to 100,000 characters of text (the rest is
  marked as cut). While a turn runs, `activity` names the tool call in
  progress, "Thinking…" when none is running and no text has arrived, and
  "Writing the answer" while text streams.
- Tool rows in a child transcript are titled with a short label built from
  the tool call ("Run git status", "Read ~/app/src/x.py", "Search TODO",
  "Fetch docs.python.org", "Looking up tools"); the ACP tool kind is in the
  row's `input.acp_kind`.
- `turn_timeout_s` (0 = none) is a wall-clock limit per turn. A quiet
  harness is not a failed one; only the limit ends a turn.

```sh
agentos acp sessions                      # live from the gateway, else the stored records
agentos acp cancel agent:main:acp:1a2b3c4d
agentos acp close agent:main:acp:1a2b3c4d --discard   # also forget the resume record
agentos acp run claude "continue" --resume <acp-session-id>
```

Gateway RPC for UIs: `acp.sessions` lists sessions with a live harness
process; each row has `agent_name` (registry display name), `activity` (a
short label of the current or last step, such as `Read ~/app/src/x.py`,
`Run pytest -q` or `Writing the answer`), `activity_kind` (the ACP tool
kind `read|edit|delete|move|search|execute|think|fetch|other`, or `text`
while the answer streams), `turn_tool_calls` and, during a turn,
`turn_elapsed_s`. `acp.status {session_key}` returns the same fields for
any ACP session, live, idle or closed, plus `idle`, `closed`, `mode`,
`harness_mode`, `cwd` and `last_turn`; a non-ACP key fails with
`ACP_SESSION_INVALID`. `acp.cancel {session_key}` stops the running turn
(and any queued one); `acp.close {session_key, discard?}` closes the
session for good.

## Subagents and teams

A subagent, or a team member (a coordinator and its specialists, see
[Agents](agents.md#the-whole-team-at-once)), runs unattended: nobody is typing in
its session. Who can answer its harness's permission prompts depends on who
started the chain:

| Chain started by | In the live workspace or an `allowed_cwds` directory (`ask`, the default) | With `worktree: true` |
| --- | --- | --- |
| You, at the console, the desktop app or the CLI | Allowed. The prompts come to your approval queue. | Allowed. Under Bypass nobody is asked, under Auto only a command that cannot be taken back comes to you, under Ask every prompt does (`owner_worktree_mode` unset follows the turn's permission mode; an `allowed_cwds` directory follows it the same way). A team member may take a worktree of your project. |
| You, in your own direct message (`permissions.owner_dm_mode`) | Allowed. The prompts come to your approval queue and to that DM with Approve / Deny buttons. | The same as at the console. |
| A channel stranger or group, an OpenAI-compatible API request, a connection the gateway knows is an agent's | Refused at spawn (`reason: unattended_requester`, or the API refusal). | Refused the same way. |
| A scheduled job | Refused in the run and its subagents whatever the mode, unless you gave the job a [coding-harness grant](#scheduled-jobs). | With the grant: the job's fixed mode, in a worktree of the job agent's workspace or of the main agent's. |

This holds at any depth (your subagent's own subagent, coordinator → specialist).
Each prompt names the agent that asked and its harness session first, before
the harness's own text, for example `[asked for agent researcher in
agent:researcher:subagent:…; harness session agent:researcher:acp:…] Claude Code
wants to edit: Write hello.txt`. A follow-up another agent sends (a coordinator
following up its specialist's harness) names that agent. An
unanswered prompt is rejected after `approval_timeout_s`. Who started the chain
is recorded by the gateway when each child is spawned, never read from anything
a model writes. A turn someone else queues on one of your subagents (a scheduled
job, a channel, another session) does not count as yours, nor does a console
turn sent over a connection the gateway recognizes as an agent's (an agent
token, a process the gateway started, an open exec window: `agentos chat` from
an agent's shell), and after a restart a child spawned before it counts as
unattended. Every harness turn, a follow-up included, runs under the strictest of
the mode it was spawned with, the mode the config gives its agent now, and the
mode the config gives the agent that sent the follow-up: removing an agent's
`agent_permission_modes` entry, or a gateway-wide `deny-all`, reaches existing
harness sessions on their next turn, and a session spawned under `ask` stays at
`ask` if you loosen the config later. Who answers the prompts depends on who
sends the follow-up. Sandboxed, workspace-locked and tool-restricted requesters stay
refused as before (`sandboxed_requester`, `restricted_requester`).

**What comes back.** A harness that worked in a managed worktree ends with a
completion that says where the work is: `worktree=<path> branch=<branch>
base=<ref>`, `changes=` (`git diff --shortstat` since the branch left your
history, plus the number of commits on it), `uncommitted=` when it left files
uncommitted, and `merge_with=git -C <repo> merge <branch>`. Nothing is merged
or removed for you: the parent (or you) runs that command, and
`agentos acp sessions` still lists the session. A child that was refused a tool
call (a path it may not write, a tool a subagent does not have, a harness
spawn that was refused) reports it too: its completion carries
`blocked_tools`, the parent reads `refused_tools=...` beside the child's
status, and the console's Session tab marks the row. The notice posted to the
parent's chat names the refused tools only; the reasons, which can carry a
path on your host, stay in the parent's report and the console.

**Managing its own harnesses.** In a chain you started, a subagent also has
`subagents` and `acp` for the sessions its own chain started: its own harness,
and one a subagent it spawned started (a coordinator stops or redirects its
specialist's harness with `subagents(action="kill" | "steer", session_key=...)`).
`subagents(action="list")` shows those deeper sessions with `started_by`. A
harness session another chain started is refused, also when it belongs to a
subagent of the same agent. `acp set_mode` / `set_model` follow the
[harness-mode rule](#permission-modes) and are refused to a subagent that could not start a harness itself
(sandboxed, workspace-locked or without `exec_command` / `write_file`); `acp
doctor` is not available to a subagent, as it launches a harness process outside
the spawn checks. Under `[session_access] visibility = "self"` a subagent keeps
to the sessions it spawned directly. Subagents of every other chain have
neither tool. A team can also schedule a job that drives a harness: see
[Jobs a team you started schedules](scheduling.md#jobs-a-team-you-started-schedules).

**Per-agent mode.** To let one agent's harnesses edit and run commands without
asking anyone, for example a specialist you hand long coding tasks to, give that
agent its own mode in `[acp] agent_permission_modes` (keyed by AgentOS agent id):

```sh
agentos config set acp.agent_permission_modes '{ researcher = "approve-all" }'
```

Use `"auto"` in place of `"approve-all"` to keep one check: the harness still
edits and runs commands unasked, but a command that cannot be taken back is
asked about when you can answer and rejected when nobody can.

`config set` replaces the whole table, so list every agent you keep. The entry
applies to every chain that runs as that agent, not only chains you start: its
channel bindings, and any agent allowed to spawn it as a subagent, a chain a
channel stranger started included (a scheduled run is refused whatever the
entry says, unless the job has its own [grant](#scheduled-jobs)). An agent
at `approve-all` or `auto` must spawn with `worktree=true` or into an `[acp]
allowed_cwds` directory; anything else is refused with
`ACP_WORKTREE_REQUIRED`. That rule sets where the harness starts; it does not
contain it: an `approve-all` harness has the host shell and can reach any path
your user can. The key is
yours alone like `permission_mode`: an agent's connection, or one that proved
nothing (`unbound`), cannot write it, an edit of the config file waits for
`agentos config reload`, and a spawn can only ask for a stricter mode
(`permission_mode` on `sessions_spawn`), never a looser one.

**When nobody can answer.** `ask` and `approve-reads` both ask for every edit and
command, so an unattended spawn under either (with `non_interactive_permissions =
"fail"`) is refused at spawn instead of failing on its first edit. The refusal
says what makes it work: start the work yourself from the console or your DM, or
set that agent's mode as above. `non_interactive_permissions = "deny"` lets such a
harness start but rejects every edit and command it asks for.

### Scheduled jobs

A scheduled run and every subagent under it are refused a harness
(`runtime='acp' is unavailable in a scheduled run and its subagents`) whatever
`[acp]` says, because a harness has its own shell outside the job's tool
surface. You lift that for one job by granting it the harnesses it may use:

```sh
agentos cron add --cron "0 3 * * *" --job-kind agent_turn --name nightly-fix \
  --acp codex --acp-mode approve-all --text "Have Codex fix the failing test in ~/Code/my-app."
```

The job's run, and its subagents when it also has `--delegation`, may then
start the named harnesses with `sessions_spawn(runtime="acp")`. The grant fixes
the permission mode (`approve-all` when `--acp-mode` is omitted, `approve-reads`
or `deny-all`; never `ask`, and what the mode does not approve is rejected
rather than asked): a
gateway-wide `deny-all` and a stricter `agent_permission_modes` entry for the
job's agent still win, the gateway-wide default mode does not apply. The
harness must start with `worktree=true` or under `allowed_cwds` (a job that
runs as a team member may take a worktree of the main agent's workspace), is `oneshot`,
returns its answer inside the run, and is stopped by the job's timeout, a
cancel or the end of the run. Only you can give, change or remove the grant.
Details: [`scheduling.md`](scheduling.md#let-a-job-drive-a-coding-harness).

## Configuration

All keys live under `[acp]` (see also
[`configuration.md`](configuration.md#acp-coding-harnesses)):

```toml
[acp]
enabled = true                      # false = no ACP spawns, agentos acp run refuses
default_agent = "claude"
allowed_agents = ["*"]              # ids sessions_spawn(runtime="acp") may launch
permission_mode = "ask"             # ask | auto | approve-all | approve-reads | deny-all
agent_permission_modes = {}         # per AgentOS agent id, e.g. { researcher = "approve-all" }
# owner_worktree_mode = "approve-all" # a managed worktree of a chain you started; unset: follows permissions.mode
non_interactive_permissions = "fail"  # fail | deny (ask mode with nobody to answer)
approval_timeout_s = 900
turn_timeout_s = 0                  # 0 = no wall-clock limit
max_concurrent = 8                  # live harness sessions per gateway (1-64)
persistent_idle_s = 1800            # stop an idle persistent harness after this long; 0 = never
# state_dir = "~/.agentos/state/acp"
isolate_codex_home = true
install_missing_adapters = true     # allow npx -y / uvx downloads on first use
stream_delivery = "live"            # live (text streams as it arrives) | final_only
allowed_cwds = []                   # extra dirs a harness may use as cwd (besides workspace / worktrees)

[acp.agents.cursor]                 # per-harness override
command = "agent"
args = ["acp"]
env = { HTTPS_PROXY = "http://127.0.0.1:8080" }
```

`command` + `args` replace the registry launch for that id; an entry with
only `env` keeps the registry launch and adds variables. You can also add a
harness that is not built in by giving it a new id and a `command`.

State lives in `<state>/acp/` (default `~/.agentos/state/acp/`):
`sessions/`, `leases/`, `codex-home/`, `worktrees/`, and
`logs/<record_id>.stderr.log` (the harness's stderr, redacted, last 256 KiB).

## Troubleshooting

Start with `agentos acp doctor <id> --probe`; it shows the exact launch
command, missing CLIs, and whether ACP `initialize` succeeds.

- **The first turn hangs for a minute.** The `npx` / `uvx` launch downloads
  the adapter on first use. Install it once (`npm install -g
  @agentclientprotocol/claude-agent-acp`, `npm install -g
  @agentclientprotocol/codex-acp`) and `doctor` shows `installed`. With
  `install_missing_adapters = false` the download is refused and `doctor`
  says so.
- **`ACP_HARNESS_MISSING`.** The harness CLI is not on the gateway's `PATH`.
  Install it, or set `[acp.agents.<id>] command` to an absolute path. A
  gateway started by launchd or the desktop app may have a shorter `PATH`
  than your shell.
- **Claude Code says it is not logged in.** Do not add `--bare` to a Claude
  launch override: bare mode skips OAuth and the keychain, so subscription
  logins stop working. Run `claude` once interactively to refresh the login,
  or export `ANTHROPIC_API_KEY`.
- **Codex prints skill or frontmatter errors.** Codex loads skills from
  `~/.agents/skills`; a `SKILL.md` there with invalid YAML frontmatter makes
  it log errors (see `<state>/acp/logs/<record_id>.stderr.log`) and can fail
  the session. Fix or move that skill.
- **Codex asks to trust the directory.** Leave `isolate_codex_home = true`;
  the isolated home marks the session directory trusted. With it off, run
  `codex` once in that directory and trust it.
- **Harness processes left over after a crash.** Every harness gets a lease
  file in `<state>/acp/leases/` and an `AGENTOS_ACP_LEASE` marker in its
  environment. At gateway start, AgentOS stops leftover processes whose pid,
  command and marker match a stale lease, and never touches anything else.
- **`ACP_AGENT_NOT_ALLOWED`.** The id is not in `[acp] allowed_agents`, or
  `[acp] enabled = false`.
- **`ACP_CWD_NOT_ALLOWED`.** The spawn's `cwd` is outside the workspace,
  the managed worktrees and `[acp] allowed_cwds`. Run the `agentos config
  set acp.allowed_cwds ...` command from the error message.
- **`ACP_SESSION_CLOSED`.** The session was closed by you (`acp
  close`, `subagents kill`). Spawn a new one; `resume_session_id` (in the
  error) continues the harness conversation.
- **`ACP_UNAVAILABLE` from `agentos acp sessions/cancel/close`.** The
  running gateway has no ACP session manager (older build, or ACP disabled).
  `agentos acp list` / `doctor` still work locally.
- **`runtime='acp' is unavailable in a scheduled run and its subagents`.** The
  job has no coding-harness grant, or its run has ended. Grant it from your own
  terminal: `agentos cron update <id> --acp <harness ids>` (see
  [Scheduled jobs](#scheduled-jobs)).
- **`ACP_AGENT_NOT_GRANTED`.** A scheduled job asked for a harness its grant
  does not name; the error lists the ones it does.
- **`ACP_AGENT_SESSION` from `agentos acp run`.** It was run inside an agent
  session. Run it from your own terminal, or use `sessions_spawn(runtime="acp")`.
- **`ACP_AGENT_NOT_ALLOWED` with `reason: unattended_requester`.** A subagent,
  scheduled job, channel or API turn you did not start yourself spawned a harness
  under `ask` or `approve-reads`. Start the work from the console or your own DM,
  or set that agent's `acp.agent_permission_modes` entry to `approve-all` (see
  [Subagents and teams](#subagents-and-teams)).
- **`ACP_HARNESS_MODE_NOT_ALLOWED`.** The `harness_mode` (at spawn, or through
  `acp set_mode`) may stop the harness asking, and the session does not run under
  `approve-all`. Leave `harness_mode` unset or pick one the error lists. On a
  follow-up: the session was left in such a mode and its mode is no longer
  `approve-all`; close it and spawn a new one.
- **`ACP_WORKTREE_REQUIRED`.** The spawning agent is at `approve-all` or `auto` in
  `acp.agent_permission_modes`: spawn with `worktree=true` or a `cwd` under
  `[acp] allowed_cwds`.
- **`ACP_WORKTREE_REPO_OUTSIDE`.** `worktree=true` on a directory that is not
  a git repository of its own but sits inside a larger one. Run `git init`
  there, or add the larger repository's top to `[acp] allowed_cwds`.
- **`ACP_WORKTREE_CONFIG_INVALID` / `ACP_WORKTREE_PREP_FAILED`.** The
  repository's `.agentos/worktree.toml` or `.worktreeinclude` cannot be used as
  written, or a path in it is missing, tracked, not ignored, a symlink, or over
  the 50 MiB budget. The error names the file, key and path; see
  [Preparing a worktree](#preparing-a-worktree).
- **`ACP_WORKTREE_GIT_CONFIG_REFUSED`.** The repository's git config could not
  be read (a syntax error, an unreadable include), or it names a filter driver
  or hook the gateway cannot switch off (the name holds `=`, a line break or
  bytes that are not valid UTF-8), so the gateway ran no git command there. Fix or
  remove the entry `git config --list --show-origin` points at; see
  [Permission modes](#permission-modes) for why the gateway's git runs no
  repository command.
- **`ACP_WORKTREE_SETUP_REFUSED`.** The setup command was blocked or denied by
  the requester's own command checks, or needs an approval nobody can give in
  that turn (a scheduled job also needs an `approve-all` grant).
- **`ACP_WORKTREE_SETUP_FAILED`.** The setup command exited non-zero, timed out
  (`setup_timeout_s`) or was interrupted; the error carries its last lines.
  Fix it and spawn a new session.
- **`ACP_WORKTREE_SETUP_UNREAD`.** The session's row could not be read before
  its first turn, so its setup state is unknown: the setup command is not run
  and the harness is not started. The setup stays pending; send the turn again.
- **`ACP_PERMISSION_PROMPT_UNAVAILABLE`.** A harness asked for permission in a
  session nobody can answer (`ask` or `approve-reads`). Same fixes as
  `unattended_requester`; `non_interactive_permissions = "deny"` rejects such
  prompts instead of failing the turn.

Read next:

- [`sessions.md`](sessions.md)
- [`approvals-and-permissions.md`](approvals-and-permissions.md)
- [`cli.md`](cli.md#acp-coding-harnesses)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
