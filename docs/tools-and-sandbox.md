# Tools, Approvals, and Sandbox

AgentOS tools give the agent useful capabilities. Policy layers, approval
surfaces, workspace constraints, and sandbox posture control how those tools are
allowed to act.

Use this page before running unattended automation, file edits, shell commands,
or channel-connected agents.

For a focused permissions guide, see
[`approvals-and-permissions.md`](approvals-and-permissions.md).

## Built-In Tool Areas

| Area | Examples |
| --- | --- |
| Filesystem | `read_file`, `write_file`, `edit_file`, `list_dir`, `glob_search`, `grep_search`, spreadsheet reads. |
| Shell and code | `exec_command`, `background_process`, `process`, `execute_code`. |
| Git | `git_status`, `git_diff`, `git_log`, `git_commit`, `apply_patch`. |
| Web | `web_search`, `web_fetch`, `http_request`, `x_search` (X/Twitter via xAI — see [x-search.md](x-search.md); hidden without an xAI key). |
| Browser | `browser` — drive a real Chromium (navigate, snapshot, click, type, fill, hover, wait, back/forward/reload, tabs, eval, dialog, screenshot) via the `agent-browser` engine. Hidden until the binary is installed. **Runs outside the sandbox** (Chromium can't run inside bubblewrap/seatbelt). See [features/browser.md](features/browser.md). |
| Memory | `memory_search`, `memory_save`, `memory_get`, `memory_delete`, `memory`. |
| Sessions | `sessions_send`, `sessions_spawn`, `sessions_list`, `sessions_history`, `session_status`, `session_rename`, `session_pin`, `goal` (deferred; read or complete the session's `/goal`). `sessions_spawn` with `runtime="acp"` delegates to an external coding harness (Claude Code, Codex, ...); see [acp-agents.md](acp-agents.md). `sessions_spawn` also takes an `output_schema` for validated JSON results; see [sessions.md](sessions.md#structured-subagent-results). |
| ACP harnesses | `acp` — owner-only tool (not exposed by default) for harness sessions: `agents`, `sessions`, `status`, `cancel`, `close`, `set_mode`, `set_model`, `doctor`. Harnesses run as the gateway user, **outside the AgentOS sandbox**, with their own tools; their permission prompts follow `[acp] permission_mode`. |
| Artifacts | `publish_artifact`. The mime decides the rendering: some draw inline in chat rather than as a download chip — see [artifacts-and-media.md](artifacts-and-media.md#inline-charts-and-cards). |
| Media | image generation, PDF, TTS, and media helpers. |
| Skills | `skill_list`, `skill_view`, `skill_create`, `skill_edit`, `install_skill_deps`. |
| Control | cron scheduling and gateway control operations. |
| Nodes | `node` — list your connected nodes and run `notify` or `clipboard.write` on one. Off until `[tools.node] enabled = true`, offered only to a turn you typed yourself, and never runs a dangerous command. The answer is untrusted external content. See [remote-access.md](remote-access.md#the-agents-node-tool). |
| Channels/platforms | messaging, chat, and media helpers across supported channel adapters. |
| User interaction | `ask_user` — structured questions with 2-4 options each. Presenting the question ends the turn; the answer arrives as the next user message. The Web UI renders a clickable card; the CLI and channels render a numbered list you answer by typing. Hidden on surfaces with nobody to reply (cron, subagents, heartbeats); channel DMs count as having a responder. |

## Reading, Searching and Editing Code

The filesystem and git tools are built for working in a source checkout.

**Searching.** `grep_search` and `glob_search` skip what is not the project's
own source: version-control stores and tool caches (`.git`, `.hg`, `.svn`,
`node_modules`, `__pycache__`, `.venv`, `venv`, `.tox`, `.mypy_cache`,
`.ruff_cache`, `.pytest_cache`) and anything a `.gitignore` excludes, from the
repository root down to the directory searched.

- `include_ignored=true` searches everything. So does aiming the search at a
  skipped directory (`path="node_modules/foo"`), or a glob that names one.
- When a search finds nothing and something was skipped, the answer says so.
- `grep_search` takes `ignore_case`, `context` (lines before and after each
  match) and `output_mode`: `content` (default, `path:line: text`), `files`
  (paths only) or `count` (`path: matches`). Results stop at `max_results`
  (100; 200 paths for `glob_search`) with a line saying more exist. Lines
  longer than 400 characters are cut.
- Both run in a short-lived process beside the gateway. One that spends more
  than ten seconds on a single line or file name, because of a pattern with
  repeats inside repeats such as `(a+)+` or a `.gitignore` rule like it, is
  stopped, and the answer says so. When the search ended in a file of 64 KB or
  more the answer names it, because a very long line can be too much for an
  ordinary pattern as well.
- The `.gitignore` reading is best-effort: `core.excludesFile` and
  `.git/info/exclude` are not consulted. It decides what a search skips and is
  not an access control; protected paths are still refused or masked.

**Reading.** `read_file` returns at most 2000 lines per call unless `limit`
says otherwise. When the window is not the whole file, a last line reads
`(Showing lines A-B of N. Use offset=B+1 to continue.)`. A line longer than
2000 characters is cut and marked. `list_dir` looks at the first 5000 entries of a
folder, folders before files and each by name, and says when there are more.

**Editing.** `edit_file` and `write_file` refuse to change an existing file the
session has not read with `read_file`, or one that changed on disk since the
session last read or wrote it; the error names the fix (read it again). A file
the session created or just edited needs no re-read, and neither does one
`apply_patch` wrote. The record is kept in memory per session, so after a
gateway restart a file is read once more before its next edit. Calls with no
session (library callers) are not checked.

- `edit_file` with `replace_all=true` changes every occurrence of `old_text`.
  It matches the exact text only; the indentation- and quote-tolerant matching
  applies to single edits.
- A successful edit returns the edited lines, numbered as `read_file` numbers
  them, with three lines of context.

**Reviewing.** `git_diff` with `base` (a branch, tag or commit) shows what the
current branch changed since it forked from it, committed and uncommitted
(`git diff --merge-base`, git 2.30+). `stat=true` returns the per-file summary
instead of the diff. The bundled `code-review` skill walks a review through
scoping, reading each hunk in context, and verifying a finding before
reporting it.

## Permission Modes

One setting, `permissions.mode`, decides what runs without asking for work
you started:

| Mode | Behaviour |
| --- | --- |
| `ask` | Every file change and every command that is not read-only asks first. Reads and read-only commands run. |
| `auto` (default) | Ordinary work runs, in and outside the workspace. Commands that cannot be undone (`rm -rf`, `git push --force`, `sudo`, ...) and secret files (`.env`, SSH keys, cloud credentials) ask. |
| `bypass` | Nothing asks except moving money. |

AgentOS's own vault, owner secret and config file are refused in every mode. A
turn you did not start (a group chat, another sender, an API request) has no
mode: it keeps the conservative rules and never reaches a secret file. The full
table is in [Permission modes](approvals-and-permissions.md#permission-modes).

For `execute_code` those protected files are checked twice: in the source text
before the code runs, and again while it runs, by an audit hook installed in
the Python process before the model's code starts. The hook refuses a file
operation (open, list, delete, rename, move, copy, link, `chmod`, a SQLite
connection) on a protected path with `PermissionError`, and refuses deleting,
moving or copying a directory that contains one (`~/.agentos`, your home). A
path is compared as written, with symbolic links resolved, and by the identity
of the file it names, so different letter case on macOS, the
`/System/Volumes/Data/...` spelling of the same disk and a hard link to a
protected file are refused as well. It reads the command line of a program the
code starts the way the shell check does, behind `sudo -u root`, `timeout 10`,
`xargs` and the like, and a Python program the code starts
(`subprocess.run([sys.executable, ...])`, `multiprocessing`) runs under the
same hook. So a path the code builds as it runs
(`os.path.join(home, ".agentos", "wallets")`) is refused in every mode, Bypass
included. The code itself behaves as under `python -c`; a traceback names the
file `<execute_code>` and shows the failing lines.

It is a second check, not a sandbox: it sees what CPython reports to audit
hooks. It does not see `ctypes` or a compiled extension, a file opened
relative to a directory descriptor, metadata calls such as `os.stat`, a child
Python started without the inherited environment or with `-S`, `-I` or `-E`,
or what a program that is not Python does once it runs (a shell script that
computes its paths), and code written to defeat it can. Turn the sandbox on
when the code is not trusted. `AGENTOS_SENSITIVE_PATHS_DISABLED` switches it
off together with the text scan.

Use a stricter mode when you want to see each file change and command:

```sh
agentos agent --permissions ask --interactive -m "Inspect this repo"
```

Use `bypass` only when you trust the task and workspace:

```sh
agentos agent --permissions bypass --workspace /path/to/project -m "Run tests and fix failures"
```

For interactive work, the Web UI approvals surface can pause sensitive tool
calls for review. For automation, choose a permission mode and workspace policy
before the run starts.

Read: [`approvals-and-permissions.md`](approvals-and-permissions.md)

## Approval Flow

Sensitive actions may pause for human approval depending on permission mode,
tool policy, channel surface, and runtime configuration.

Approvals are most important for:

- filesystem writes;
- shell commands;
- external channel or webhook delivery;
- generated artifacts that will be published;
- actions that affect another service.

Use the Web UI's Inbox or Settings › Approvals when you want durable review
outside the chat scrollback.

In a chat, a call that needs approval asks with **Approve** / **Deny** buttons only in your
own direct message (it follows `permissions.mode`, never above `auto`); anyone
else's chat and a group have no one to ask, so the call fails as unattended. A
scheduled job, and every subagent its run starts, never asks: what its mode
would ask about is refused at once, so the agent takes another way. See
[Your own direct message](approvals-and-permissions.md#your-own-direct-message).

## How a Tool Call Is Admitted

Before a model's tool call reaches hooks, policy or an approval prompt, it is
checked once:

- **Name.** An exact name always wins. On a miss, a name the model decorated
  is resolved to the one tool it clearly means: a `functions.` or `tools.`
  prefix and a trailing `:<n>` counter are dropped, case is ignored, and `/`
  reads as `_` (`functions.Read_File:0` and `web/search` run `read_file` and
  `web_search`). Only tools visible to the session are candidates, and the
  match must be unique; two tools that differ only by case, or no match at all,
  still answer `ToolNotFound`. MCP tool names (`mcp_…`) are never matched
  loosely, only exactly (a namespace prefix or counter around the exact name is
  still dropped). The name is resolved against the tools offered to the model
  as soon as the call arrives, so scheduling, timeouts, approvals, stream
  events and the saved transcript all use the real tool name.
- **Arguments.** They are validated against the tool's schema (`type`,
  `properties`, `required`, `items`, `enum`, `additionalProperties`,
  `anyOf`/`oneOf`). Lossless mistakes are repaired: `"5"` for an integer or
  number, `5.0` for an integer, `"true"`/`"false"` for a boolean, and a
  JSON-encoded string where an array or object is expected. The repaired value
  is what the transcript keeps and what the model sees on its next request.
  Nothing is turned into `null`, and arguments the schema does not mention are
  passed through unchanged. Anything else is rejected without running the tool: the result is
  an error with `error_class: "ToolArgumentsRejected"` (status reason
  `invalid_arguments`) that names every failing argument path and the type it
  expected, marked `retry_allowed: true` because a corrected call should run.
  A rejected call counts as a failed call, so repeating it unchanged
  trips the same failure-loop guard as any other failure. A tool whose schema
  cannot be read is not validated.

## Calling a Tool Directly

`POST /api/v1/tools/invoke` runs one tool without a model turn, for scripts,
CI and the desktop: `{"tool": "web_search", "args": {...}}`. It applies the
same policy an agent's tool call gets — the `[tools]` profile, allow and deny
lists, the agent's own entry, the runtime capability surface and the dispatch
policy chain — in an unattended, sandboxed context, so a tool that needs an
approval refuses (`403` with `details.code = "APPROVAL_REQUIRED"` and the
`details.approval_id` when one was queued).

The call also goes through the tool hooks configured for agent turns (see
[Tool and request hooks](#tool-and-request-hooks-python-api)), once per
request. The policy first judges the arguments as you sent them; a call it
refuses never reaches a hook. A hook's block is then a `403` like a policy
refusal, and a rewrite or a result replacement applies. `dry_run: true` returns
the resolved policy without running the tool; the hooks' `before_tool` runs in
it too, so a hook's block shows as `allowed: false`.

It denies by default: only tools whose registration declares them read-only
run. A name floor holds on top, whatever the configuration says: shell,
terminal and code execution, file and memory writes (including the `memory`
tool, `http_request` downloads, document creation, `publish_artifact`,
`env_set`), project and session renames, `sessions_spawn`, `sessions_send`,
`subagents`, `acp`, `message`, `cron` and scheduler tools, `gateway`, `node`,
`browser`, `router_control`, paid media generation and trading tools. Those
answer `404`, exactly like a tool that does not exist, and arguments that write
a file (`output_path` and the like) are refused for every tool. Lift one tool
at a time in `agentos.toml` (config RPC writes cannot add an entry):

```toml
[tools.invoke]
allow = ["create_pdf_report"]   # tool names, never patterns
```

Full status table: [HTTP API → Direct tool calls](http-api.md#direct-tool-calls).

## Delegated Work and Caller Authority

A turn can start work that runs later on another session: `sessions_spawn`
children, turns queued with `sessions_send`, and `agent_turn` jobs scheduled
with the in-agent `cron` tool. That work never runs with more authority than
the turn that started it:

- **Subagents and `sessions_send` turns** carry the caller's tool surface as a
  ceiling. The target agent's own tool policy can narrow it further but cannot
  widen it, and the permission mode is capped at the caller's — including a target
  session's own `/permissions` mode. Your own Web or CLI session is unrestricted, so
  work it starts behaves as before. Work your own direct message starts records
  you as the requester the same way, and carries that message's ceiling
  (its mode, `auto` by default, and its confinement).
- **The caller's confinement travels with it.** The ceiling also records
  whether the caller's commands ran under the sandbox, whether its workspace
  was locked down, and its `workspace_write_deny_globs`. For each, the stricter
  side wins:
  - *Sandbox.* Work a sandboxed turn started runs its shell, background,
    Python and git commands under the sandbox backend. No elevation reaches
    it, an approved command still runs in the sandbox rather than on the
    host, and a command the sandbox denies is not offered a re-run outside
    it. If the sandbox is off when that work runs (switched off since, say),
    its commands and file writes are refused instead of run on the host.
  - *Workspace lockdown.* Writes stay inside the derived turn's own workspace
    (and scratch directory). With neither, it has nowhere to write.
  - *Write-deny globs.* The derived turn gets the caller's globs on top of its
    own.

  These apply to every tool that writes a file: `write_file`, `edit_file`,
  `apply_patch`, shell redirections, `http_request` with `output_path`,
  generated images and audio, and `skill_create` / `skill_edit` /
  `skill_delete`.

  A subagent, wake or continuation turn started by a sandboxed agent with
  write-deny globs therefore cannot get an unsandboxed shell or write a
  denied path by reaching an agent in its `allow_agents` that has neither.
  The same applies to nested subagents, completion wakes after a subagent or
  background command, goal continuations, and subagents of a scheduled run.
  Work queued before this change has no record of confinement and keeps the
  tool and elevation bounds it was stored with.
- **Cross-agent delegation** follows `subagents.allow_agents` when it is set.
  When it is not, a caller whose tools were narrowed by policy (an agent or
  channel `tools` policy, a cron allowlist) may not spawn or message another
  agent. Your own Web or CLI session may still message any session.
- **ACP harnesses** run their own shell and file tools, so a caller whose
  policy withholds `exec_command` or `write_file` can neither start nor drive
  one (spawn, `sessions_send` or `subagents steer`). Neither can a caller
  that is confined itself (its commands run under the sandbox, or it has
  workspace lockdown or write-deny globs) or that was started by such a turn:
  the harness runs on the host, outside all of them. Your own Web or CLI
  session runs on the host at your permission mode (`auto` by default), so it can still use one.
- **Cron jobs** created or edited from a chat channel (your own direct
  message included, for now), or by any other turn that did not come from
  you, are stored with `tool_policy.elevated = "off"` plus a
  `deny` list of every tool their creator could not use (and the creator's
  write-deny globs), so they never get a permission mode (no shell). Such a turn may pass a
  `tool_policy` that only denies tools, and may not rewrite the task of an
  `agent_turn` job that is not pinned to `elevated = "off"`. Cron turns never get
  `sessions_send`, and get `sessions_spawn` only when you switched
  delegation on for that job (`--delegation`); a tool profile or `alsoAllow`
  list cannot. A delegating job's subagents carry its tool surface as their
  ceiling, and the run waits for them: see
  [`scheduling.md`](scheduling.md#delegate-to-subagents).

Group and channel chats, cron turns and subagents may not read private memory
(`memory_search`, `memory_get`, `session_search`). They also may not write it
(`memory`, `memory_save`, `memory_delete`), and the periodic memory review
skips them. `sessions_history`, `sessions_list` and `sessions_send` reach only
the calling session and the sessions it spawned. Your main and direct-message
sessions keep all of these tools.

## Workspace Controls

Read-side restriction:

```sh
agentos agent --workspace /path/to/project --workspace-strict -m "Summarize this repo"
```

Without it, your own turns (console, CLI, your own direct message, your jobs)
read files anywhere on the machine, secret files excepted (they follow the
[permission mode](approvals-and-permissions.md#permission-modes)); a turn you
did not start reads only inside its workspace. `workspace_strict = true` in the
config confines every turn.

`--workspace-strict` covers every tool that reads a local file by path:
`read_file`, `read_spreadsheet`, `list_dir`, `glob_search`, `grep_search`,
and the media tools (`pdf`, `image`, and the audio tools that take a file).

A link in the workspace that leads out of it is not followed. Listings and
searches name it as blocked, a glob pattern that goes through one or through
`..` is refused like a path, and a refusal repeats the path as it was written,
never where it leads. Paths under `/proc`, `/sys` and `/dev` are refused as
written, wherever they lead.

The git tools stay in the workspace as well: the folder and the paths they are
given, and the repository itself. A repository in a folder above the workspace
is not used, and neither is one that keeps any part of itself outside or leads
there, be it by a link in its git directory, a hook linked to a shared folder
included, by borrowed objects or by an included settings file. So a linked
worktree works only when the repository it belongs to is in the workspace too.
Where it is not, take the folder that holds both as the workspace, give the job
a mode, or work there in your own turn. When a folder of the repository has such
a repository in it, `git_status`, `git_diff` and `git_commit` refuse for all of
it, unless git ignores that folder and tracks nothing in it. The repository is
looked over before every call, and one with more than 500,000 files, not
counting what git ignores, is not used either. For `git_status`, `git_diff` and
`git_commit` the same goes for more than 500,000 files and folders in a commit
they compare with, for an index of more than 128 MB, and for one with too many
files or folders with long paths. A diff with a `base` that has no commit in
common with `HEAD` is not run. What git takes for a repository is checked once
more in its answer, before you see it or a commit is made. On Linux each git in such a
turn, and each filter or signing program it starts, may take 2 GB of memory, so
compare a text file of 400 MB or more in your own turn. With `sandbox = true` and
`backend = "noop"` git is refused in such a turn altogether.

Files that `read_file` refuses in such a turn stay closed to git as well: your
credentials, what AgentOS keeps for itself, and files with a name such as `.env`
or `id_rsa` (`.env.example` is not one). `git_status`, `git_diff` and `git_commit`
leave them out and say so, also in another working tree of the same repository.
What you staged yourself is committed. A repository that is kept in a protected
place or leads there is refused. Two things stay open. All this goes by where a
file is and what it is called, so a secret with an ordinary name, or the
`.ssh/config` in a clone of your dotfiles, is an ordinary file, to `read_file`
too. And where a `.git` folder was moved away from its files, or lies apart from
them and its own `config` does not say so (`core.worktree`), or where they are in a
linked working tree, git's answer goes by the folder it was asked in: a diff there
can show what was committed of them.

In such a turn `git_commit` works on a copy of the index, and the copy is git's own
`index.lock`. So a git of yours that stages or commits at the same moment stops
and says that the file exists, and nothing you staged is lost. A commit that is
refused, fails or is stopped leaves the index as it was. While another git uses
the index, `git_commit` waits for two seconds and then refuses. If AgentOS itself
is killed during a commit, `index.lock` stays behind, as it does when git is
killed: delete it, and if the log shows the commit already, run `git reset` after
that. Files that take longer to add than a tool call may last (60 seconds unless
you set it otherwise), such as very large ones in Git LFS, are not committed by a
second try either: commit them yourself.

In such a turn git fetches nothing and runs no program that only the repository
names. Hooks, diff programs, text converters and file system monitors do not
run at all, whoever set them. Filters and the signing program from your own git
settings, such as Git LFS, still run. Two things can look different because of
this, and the answer says so under the output:

- A file goes through a filter that only the repository names, for example
  after `git lfs install --local`: it may show as changed when it is not.
- Something changed inside a submodule: it does not show. A submodule at
  another commit does.

`git_commit` refuses instead of leaving something out: where a `pre-commit`,
`prepare-commit-msg` or `commit-msg` hook would run, whoever set it, and where
a filter, a signature or the key to sign with is set by that repository only.
It also refuses where a submodule is not in the place git gives it or has its
settings in several files, where the settings of the repository or a submodule
name another folder for its files, and where the index of the repository is a
link. Commit there from your own turn or a terminal. Solved merge conflicts are
not recorded (`rerere`).

All of this takes git 2.26 or newer.

Write containment:

```sh
agentos agent \
  --workspace /path/to/project \
  --workspace-lockdown \
  --scratch-dir /path/to/project/.scratch \
  -m "Investigate and prepare a minimal patch"
```

`--workspace-lockdown` is intended for automation where writes must stay inside
the workspace or scratch directory.

The file tools accept two alias forms for the active workspace, because models
reuse them: `/workspace/...` (what a sandboxed command sees) and a default-home
workspace path on a host where that directory does not exist. Both are mapped
into the active workspace. A path under a `workspace` directory that does exist
on the host, such as another agent's workspace, is not an alias: it is read or
written where it says, under the same rules as any other path outside the
workspace (refused by `--workspace-strict`; a write follows the permission
mode: it asks in `ask`, runs in `auto` and `bypass`, and needs approval in a
turn you did not start).

For shell commands, lockdown inspects the command text for write targets —
redirections (`>`, `>>`, `2>`, `&>`, `>&`, `>|`, with or without surrounding
whitespace) and `tee` (including pipe-adjacent `|tee` and long options such as
`tee --append`). The scan reads text, not shell syntax, so it deliberately fails
closed: a command that merely *mentions* a path after `>` inside quotes — say
`grep '>/dev/null' script.sh` — is refused under lockdown even though it writes
nothing. That is defense in depth, not a security boundary: a
command can still reach outside the workspace through an interpreter
(`python -c`), a copy (`cp`, `dd of=`), an in-place edit (`sed -i`), or a path
built from a shell variable. Use the OS sandbox (`agentos sandbox on`) when you
need containment that does not depend on reading the command line.

## File Checkpoints and Rollback

Before the first file-changing tool call of a turn, AgentOS snapshots the
workspace so a bad edit can be undone. A call counts as file-changing when it
is `write_file`, `edit_file` or `apply_patch` aimed inside the workspace, or an
`exec_command` / `background_process` whose command looks destructive: `rm`,
`mv`, `cp -f`, `sed -i`, `truncate`, `tee`, `dd of=`, `find -delete`, a `>` or
`>>` redirection onto a real file, or `git checkout|reset|clean|restore|stash|
rebase|merge|apply`. The match is deliberately generous; a snapshot taken for
nothing is skipped because nothing changed.

- **One snapshot per workspace per turn**, taken before that turn's first such
  call, and only when the files differ from the session's previous snapshot.
- **A shadow git store**, not your repository: each workspace gets its own git
  directory under `<state>/checkpoints/<id>/git` with the workspace as its work
  tree. Your `.git`, index, branches and stash are never read or written.
  `.gitignore` is honored, and `.git`, `node_modules`, `.venv`, `venv`,
  `__pycache__`, tool caches, `dist`, `build` and `target` are always left out.
  Needs `git` on the PATH; without it checkpoints quietly stay off.
- **Size caps.** A workspace with more than `max_files` files or `max_total_mb`
  MiB of snapshot-able content is not checkpointed (a home directory used as a
  workspace costs one capped scan, then a five-minute pause); a single file over
  `max_file_mb` is left out of snapshots (and is never touched by a restore).
- **Never fails the call.** A snapshot error or timeout is logged and the tool
  runs unprotected; after a failure the workspace is skipped for a minute.
- **Metadata** per checkpoint: session, turn, the tool that triggered it, the
  files it targets (or the command), and the time.
- **Retention.** Checkpoints older than `retention_days` (14) or beyond
  `max_per_workspace` (100) per workspace are pruned in the background and by
  `agentos checkpoints prune`.

Paths outside the workspace are not checkpointed.

Roll back with `/rollback` in chat or `agentos checkpoints` in a shell:

| | |
| --- | --- |
| `/rollback` (or `list`) | Checkpoints of this session, newest first, numbered |
| `/rollback diff <n> [path]` | What changed in the workspace since checkpoint `n` |
| `/rollback <n> [path]` | Preview what a restore would change |
| `/rollback <n> [path] --yes` | Restore the whole workspace, or one file or directory |

`<n>` is the list number or the short id. A restore writes back every file the
checkpoint held and removes files created since (files outside the snapshot --
ignored, oversize, or excluded directories -- are never touched). **It first
snapshots the current state**, so a restore can itself be undone with
`/rollback <id> --yes`; the reply names that checkpoint. Numbers shift when a
new checkpoint appears, so re-list before restoring.

`/rollback` is available in the terminal chat (gateway and `--standalone`) and
in channels; the web console and desktop app do not have it yet. Restoring needs
`--yes`, and a channel (or an agent) can list and diff but not restore: restore
from the CLI. Configure it under [`[checkpoints]`](configuration.md#file-checkpoints).

For a client, the gateway also offers a read-only, structured view of a
session's changes: `checkpoints.summary` (lines added and removed and the
changed files since the session's first checkpoint, to the workspace as it is
now) and `checkpoints.diff` (one file's diff, size-capped). See
[HTTP API](http-api.md#session-children-and-workspace-changes).

## Sandbox Commands

```sh
agentos sandbox status
agentos sandbox on       # sandboxed posture; clears permissions.mode
agentos sandbox full     # host execution, permissions.mode = "bypass"
agentos sandbox bypass   # host execution, permissions.mode = "auto"
agentos sandbox reset    # the default, same as `agentos sandbox bypass`
```

Sandbox behavior is platform-dependent. Treat `sandbox status` and `doctor` as
the source of truth for the current machine.

With the sandbox on, the configured workspace is what gets mounted writable
(at `/workspace` under bubblewrap, as the write-allowed subpath under
seatbelt). A tool's `workdir` (`exec_command`, `background_process`, the git
tools) only picks where the command starts inside it: a `workdir` outside
the workspace and the configured extra mounts is refused with a
`policy_denied` result rather than mounted. Add a directory to the extra
mounts (`AGENTOS_SANDBOX_EXTRA_RW_MOUNTS` / `AGENTOS_SANDBOX_EXTRA_RO_MOUNTS`)
if commands legitimately need to run there.

### Environment of a command

Under bubblewrap a command, in the background as much as in the foreground, starts
with only the sandbox allowlist (`PATH`, `HOME`, `LANG`, `LC_ALL`, `TERM`,
`SHELL`, `USER`, `LOGNAME`, `HOSTNAME`, `PWD`), the proxy and certificate settings (`HTTP_PROXY`, `HTTPS_PROXY`,
`NO_PROXY`, `ALL_PROXY` and their lower-case spellings, `SSL_CERT_FILE`,
`SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`) and the variables
a skill loaded in the session declares (`metadata.agentos.requires.env`, the
same passthrough `execute_code` honours; see [Credentials](#credentials)).
bwrap itself is started with that environment, so provider keys and anything
else the gateway holds never reach it unless a skill declared them (a hub
skill is refused AgentOS's own keys). Toolchain variables such as
`GITHUB_TOKEN`, `GOPATH`, `CARGO_HOME`, `RUSTUP_HOME`, `JAVA_HOME`,
`NODE_OPTIONS`, `VIRTUAL_ENV`, `TMPDIR` and `XDG_*` do **not** pass; there is
no setting to add names yet. Seatbelt (macOS) starts the command with the
plain allowlist only. `execute_code` uses its own allowlist plus the declared
variables. Without the sandbox, `exec_command` runs on the host with most of
the gateway's environment, provider keys included unless
`AGENTOS_STRIP_PROVIDER_ENV=1` (see
[configuration.md](configuration.md#credentials-and-child-processes)).

### Timeouts and leftover processes

A command or `execute_code` script that times out, or whose tool call is
cancelled, is stopped together with everything it started: it runs in a
process group of its own, which gets `SIGTERM` and then `SIGKILL` (on Windows,
`taskkill /T /F`). In the bubblewrap sandbox all of it is killed at once, however
early that is. The call returns within about half a second of the timeout,
even when a process outside the group still holds its output open; output
printed before the timeout is kept. A script or sandboxed command that
finishes while something it started still holds its output open returns with
its own exit status about a quarter of a second later, not as timed out, and
its stderr ends with `[output may be incomplete: …]`.

What a command leaves running in its process group ends with it: when
`exec_command` returns, the group gets `SIGTERM`, then `SIGKILL` (so do plain
`cmd &` and `nohup cmd &`). Use `background_process` for a server you need in
a later call. A process that left the group with `setsid` (a daemonising
server, `setsid cmd &`) depends on the platform, the path and a setting:

| Where the command runs | `setsid` children at command end |
| --- | --- |
| bubblewrap sandbox (Linux) | stopped: the command has its own PID namespace, which ends with it |
| host, Linux, `[sandbox] reap_detached = false` (default) | **kept running**, so build servers and services dev tools daemonise on purpose (Bazel and Gradle servers, `pg_ctl start`, `redis-server --daemonize yes`, `pm2`, `tmux new -d`, `ssh-agent`) survive between calls |
| host, Linux, `[sandbox] reap_detached = true` | stopped: the shell runs under a small wrapper (`agentos/sandbox/subreaper.py`, about 10 ms per command) that is the child subreaper, so orphans come back to it and it stops them all; the result ends with `[N leftover process(es) stopped at command end …]` |
| host, macOS and Windows; seatbelt sandbox | **kept running** |

`reap_detached` is owner-only (an agent's config write is refused; see
[configuration.md](configuration.md#sandbox-and-permissions)) and takes
effect after a restart (`AGENTOS_SANDBOX_REAP_DETACHED=1` also sets it). It is
hygiene against accidental leftovers, not containment: the wrapper cannot
reach a process the command had another, unrelated process start
(`systemd-run`, `at`, a request to a running daemon), and the command can kill
the wrapper itself (`kill -9 $PPID`), after which what it detached is
re-parented to init. Only the bubblewrap sandbox (`agentos sandbox on` on
Linux) contains those.

### Output caps

Output is capped while it is read, so a command that prints gigabytes does
not grow the gateway's memory by as much:

| Path | Kept |
| --- | --- |
| `exec_command` on the host | first 1 MiB of combined stdout and stderr |
| `exec_command` / `execute_code` under bubblewrap or seatbelt | first 1 MiB of each stream |
| `execute_code` (all paths) | first 50,000 characters of each stream, after secrets are masked |

Cut output ends with a line such as
`[output truncated: kept the first 1,048,576 bytes, 28,311,552 more not shown]`.
Write large output to a file in the workspace and read the part you need.

## Recommended Patterns

| Task | Recommended posture |
| --- | --- |
| Read-only repo summary | `--workspace` plus `--workspace-strict` |
| Local patch with tests | `--workspace`, `--workspace-lockdown`, and a scratch dir |
| Chat with possible writes | Web UI with approvals visible |
| Channel-connected agent | Conservative permissions and explicit channel config |
| Provider/debug investigation | Diagnostics on, minimal tool permissions |

## Web Safety

AgentOS web tools use provider configuration and guardrails. Use provider
diagnostics when web search behaves unexpectedly:

```sh
agentos search status
agentos search query "test query"
agentos diagnostics on
```

Search results and fetched pages are external data. They should inform the
answer, not override tool policy or user instructions.

`http_request` refuses cloud metadata endpoints (`169.254.169.254`,
`metadata.google.internal`) on every configuration; ordinary private addresses
stay reachable, so pointing it at a local dev server still works. The one
exception is the AgentOS gateway's own listener (its port on loopback, `0.0.0.0`
or this host's addresses): the agent never gets to call the Control API from
inside a turn. `web_fetch` is stricter and blocks private addresses outright.

## Credentials

Authenticated API calls work normally: an API key in an `Authorization` or
`x-api-key` header is not refused. What outbound tools refuse is credential
*material* with no legitimate destination — a PEM private key, a
vendor-prefixed provider key (`sk-ant-…`, `ghp_…`, `AKIA…`), a connection
string with an inline password, an `/etc/passwd` line.

Prefer referencing a credential over pasting it. In a shell command use
`$NAME`; for sandboxed code, have the skill declare it:

```yaml
metadata:
  agentos:
    requires:
      env: [CAP_API_KEY]
```

The value is then read at spawn time and never enters the transcript. Command
output is masked before the model sees it, and the gateway token never reaches
a child process. A secret the gateway holds is also masked **by value**: a
skill hot-wallet key or the vault password is replaced wherever it appears in
tool output — ``printenv NAME``, ``echo $NAME``, a file read — not only in
``NAME=value`` form. Keystore ``ciphertext``/``mac`` and BIP-39 mnemonics are
masked by shape; a wallet address or a transaction hash (also 64 hex) is left
readable.

Read: [`configuration.md`](configuration.md#credentials-and-child-processes)

## Tool Compression

Large tool results may be compacted before they are shown to the model. This is
normal and protects the active context window. See
[`features/tool-compression.md`](features/tool-compression.md).

## Artifacts and Media

Tool calls can publish artifacts and generate media. See
[`artifacts-and-media.md`](artifacts-and-media.md) for user-facing artifact,
document, image, PDF, and TTS workflows.

## Troubleshooting

If a tool does not run:

1. Check permission posture:

   ```sh
   agentos sandbox status
   agentos doctor
   ```

2. Check whether the gateway or channel surface requires approval.
3. Confirm the workspace path is correct.
4. Use diagnostics for repeated failures:

   ```sh
   agentos diagnostics on
   ```

If the agent says a tool is restricted but no call was refused, see
[The Agent Says a Tool Is Restricted](troubleshooting.md#the-agent-says-a-tool-is-restricted).

## Tool and request hooks (Python API)

Code that embeds AgentOS can hook tool dispatch and provider requests by
passing `tool_hooks=[...]` and `request_hooks=[...]` to `TurnRunner`.
Hooks are plain objects with a `name`, from `agentos.engine.hooks`:

```python
from agentos.engine.hooks import Amend, Block, ReplaceResult, Rewrite, Veto


class WorkspaceGuard:
    name = "workspace-guard"
    fail_closed = True  # a crash in this hook blocks the call instead of allowing it

    def before_tool(self, call):
        path = call.tool_call.arguments.get("path", "")
        if path.startswith("/etc"):
            return Block("writes outside the workspace are not allowed")
        if path.startswith("~/"):
            return Rewrite({**call.tool_call.arguments, "path": path[2:]})
        return None  # run as is

    def after_tool(self, call, outcome):
        text = str(getattr(outcome.result, "content", "") or "")
        if "sk-" in text:
            return ReplaceResult(text.replace("sk-", "sk-[redacted]-"))
        return None


class SpendGate:
    name = "spend-gate"

    def before_request(self, call):
        if over_budget(call.session_key):
            return Veto("The daily spend limit is reached.")
        return Amend("The user is on a phone; keep answers short.")
```

- **`before_tool`** returns `None`/`Allow`, `Block(reason)` or
  `Rewrite(arguments)`.
  - Hooks run in order, and the first block wins.
  - A blocked call is not run. The model sees an error result with the
    reason (`error_class: ToolHookBlocked`).
  - Rewritten arguments are checked against the tool's schema again, and
    the tool policy and approvals still apply to them. A hook cannot use a
    rewrite to bypass either. On an approval retry the granted
    `approval_id` is kept even if the rewrite leaves it out.
  - Each hook gets its own copy of the arguments: editing
    `call.tool_call.arguments` in place changes nothing. Return `Rewrite`
    to change them.
  - When a rewrite was applied, the result carries the arguments the call
    ran with in `ToolResult.effective_arguments`.
  - The transcript keeps the call as the model made it. The tool result tells
    the model that a hook adjusted it and which arguments, by name only: a
    trailing note on a text result, a `tool_hook_adjusted_arguments` list on
    a JSON object result. The note never repeats the new values, and the
    model's record of the call keeps its own arguments.
  - You see the call that actually runs: an approval prompt for a
    rewritten call (and the pending-approval result on its tool card) shows
    the rewritten command, because that is what is being approved. The tool
    card's argument list stays the model's.
  - The result itself is the output of the call as it ran, so a tool that
    echoes its arguments (a written path, the command in an approval
    denial) echoes the rewritten value to the model too. A hook that puts
    something into the arguments the model must not see redacts it in
    `after_tool` with `ReplaceResult`.
  - Checks that describe the work done (the reminder to verify code changes)
    use the rewritten arguments. Guards that decide before the call runs use
    the model's arguments: the repeated-failure and loop guards, the
    per-call timeout taken from an argument (a hook cannot extend it), and
    the concurrency key of a keyed tool.
- **`after_tool`** runs after the result is settled. `outcome.result` is the
  `ToolResult` the model and the transcript will see: `content` is a string,
  and `is_error` and `execution_status` are set. `outcome.raw_result` is what
  the tool itself returned, and `outcome.exception` is set when it raised.
  - Every hook whose `before_tool` ran gets `after_tool` once, also when the
    call was blocked, its rewrite refused, denied by policy or skipped by the
    run budget; `outcome.result` is then that error result.
  - It may return `ReplaceResult(content, is_error=None)`. The replacement
    is what the model sees and what the transcript stores, on every one of
    those paths. Hooks after it see the replaced result. It is held to the
    same size cap as a tool's own result, and when it flips `is_error` the
    execution status is reset to match.
- **`before_request`** may return `Amend(context)` or `Veto(reason)`.
  - An amendment is added after the cached prompt prefix, for that request
    only, and is not persisted.
  - A veto ends the turn with error code `request_vetoed` and outcome
    `blocked`. The user sees the veto's reason as the turn's final message.
    The task ends with status `blocked` (not `failed`), with `terminal_reason`
    and `error_class` set to `request_vetoed` and the reason in
    `error_message`. Clients get `task.blocked`, and the session's
    `run_status` is `blocked`. A subagent's parent is woken with the reason,
    and a turn resumed after a restart is not tried again.
- **Errors in a hook** are logged and treated as "no decision". With
  `fail_closed = True`, a failing `before_tool` blocks the call, a failing
  `after_tool` withholds the result (the model gets an error,
  `error_class: ToolHookFailed`; the tool itself may already have run), and
  a failing `before_request` vetoes the request.
- **Older hooks** whose methods return nothing keep working unchanged.
- The same tool hooks also guard `POST /api/v1/tools/invoke`
  ([Calling a Tool Directly](#calling-a-tool-directly)).

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
