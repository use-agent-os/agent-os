# GitHub work

Mention an agent in a GitHub issue or pull request comment and it answers in
that thread, once. You choose the repository, the agent and the people who may
ask. It is off until you set it up.

The agent answers from files it can read. It does not change code, open pull
requests or run commands.

## When to use it

- People ask the same questions about a repository in its issues.
- You want an answer in the thread, not in a chat you copy from.

For scheduled reports about a repository, see [Scheduling](scheduling.md).

## Set it up

You need the [GitHub CLI](https://cli.github.com/) (`gh`) on the gateway's
machine and a **GitHub account for the agent**. Not your own: the agent never
reads its own account's comments, so it could not hear you. It needs no write
access to the repository, and is better without: reading is enough to comment.

1. **Sign the account in, in a folder of its own** under `~/.config/gh/`.
   Agents' tools are kept out of that place, so another one is refused:

   ```sh
   export GH_CONFIG_DIR=~/.config/gh/agentos-helper
   gh auth login
   gh api user --jq '{id, login}'        # the account id for the config
   gh api users/alice --jq '{id, login}' # the id of each person who may ask
   unset GH_CONFIG_DIR
   ```

2. **Give it an agent of its own, without skills**, then put a clone of the
   repository inside that agent's workspace folder, not in place of it. Clone
   with a plain address that holds no token:

   ```sh
   agentos agents add helper --skills ""
   agentos agents list                   # shows the workspace folder
   git clone https://github.com/acme/site.git <workspace folder>/site
   ```

   The agent does not update the clone. Pull it yourself, for example from a
   scheduled job.

3. **Fill in `[work]` and `[work.github]` in the config file.** Step 2 has
   written both tables with their defaults: change them, a second `[work]` is
   an error. They then hold at least:

   ```toml
   [work]
   enabled = true
   agent_id = "helper"

   [work.github]
   repo = "acme/site"
   gh_config_dir = "~/.config/gh/agentos-helper"
   account_id = 1234567
   allowed_users = [{ id = 7654321, login = "alice" }]
   ```

   Every key is in [Configuration](configuration.md#github-work).

4. **Approve and restart.** `[work]` is an owner-only setting, so run
   `agentos config reload` first, then restart the gateway. The same goes for
   every later change: from the moment you approve it until the restart,
   nothing is read, run or posted. So taking a person off the list, or turning
   the whole thing off, counts at once.

Comments written before the gateway first tried to read the repository are not
answered. If you name another repository and later come back to the first one,
reading goes on where it stopped, and what was asked meanwhile is answered
however old it is.

> **What the agent can read can end up in public.** A ticket turn can read
> every file in that agent's workspace: its `USER.md` and notes, and the
> clone's `.git` folder with the names, e-mail addresses and paths in it. Its
> prompt also names the operating system, the shell, the time zone, the
> workspace's path and some of the programs that are installed. Use an agent
> only for this, and keep nothing private in its workspace.

## What happens with a comment

The gateway reads new issue and pull request comments every
`poll_seconds`. It then reads each comment that may matter a second time,
with its author and its last editor, and decides on that text.

| Comment | Result |
| --- | --- |
| An allowed person mentions the agent | One ticket for the thread and one run |
| An allowed person mentions it again in that thread | The same ticket, another run |
| An allowed person writes in a thread with an open ticket, without a mention | Context for the next run |
| An allowed person, no mention, no open ticket | `observe`: recorded as "would accept". `off`: nothing |
| Anybody else mentions the agent | Recorded as refused |
| A bot or an app mentions it, even with an allowed account | Recorded as refused |
| Somebody else edited the comment | Refused |
| A mention that was deleted before it could be read | Recorded as refused |

- People are matched by their numeric account id. A name can be given up and
  taken by somebody else.
- A mention in a code block, inline code, a quoted line or a hidden HTML
  comment does not count.
- A comment is decided once. If you forgot the mention, write a new comment.
- Mentions that arrive while a run is going are answered together in the next.
- Who may ask is looked at again when a run starts. What a person asked who is
  not on the list any more is refused then.

## What a ticket turn can do

It can browse folders (`list_dir`) and read files (`read_file`) inside the
agent's workspace, and nothing else, whatever the comment says and whatever
your tool policy would allow. Search, history and diffs are not covered yet.
Your own policy still wins the other way: if it takes one of the two tools
away, tickets do not start.

The turn sees:

- the thread's title,
- the new comments of allowed people, at most 20, mentions before the others,
- what came before in the thread, at most 20 entries: earlier comments of
  people who are allowed now, and the agent's own replies.

An earlier comment is there only if the gateway stored it: with
`accept_mode = "observe"` that includes comments from before the first mention,
with `off` only those written since a ticket is open. The turn does not see the
issue's description or anybody else's comments. All of it is marked as
untrusted text. Nothing written on GitHub can change a setting, answer an
approval or raise a permission.

Comments and replies are shown as they were stored. **Deleting or editing one
on GitHub changes nothing for later runs.** To make the agent forget, stop the
ticket: the next one in that thread starts without anything from before. The
text itself stays in the gateway's database.

Every run has a new session of its own. Nothing said in an earlier one, by you
or by another agent, reaches the next. If somebody writes into the session early
enough for the run to read it, or steers the run, its answer is thrown away and
the ticket runs again. A message that was taken back before the model answered
is not noticed.

Runs go one at a time. One may take 10 minutes, and waiting for a free turn
slot counts.

## What a reply looks like

One comment per run, at most 8,000 characters. Before it is posted:

- hidden text is taken out, and so are characters that show nothing and could
  split a word,
- credentials the redactor recognises are masked,
- the agent's workspace folder and your home folder are replaced,
- `@names`, `/commands`, and references to threads and commits in other
  repositories are broken with an invisible character, so GitHub does not act
  on them. A bot that reads other words can still react to a reply,
- images become plain links, so nothing is loaded when somebody opens the
  thread.

The reply carries a hidden marker. After a restart or a lost connection the
gateway looks for it first, so an answer is not posted twice.

## See it and stop it

Open **GitHub** in the [web console](web-ui.md#github) (`/github`). It shows
what needs you, whether GitHub is being read and what to fix when it is not,
every ticket and what was decided on each comment. The macOS app has
[the same page](desktop-app.md#github-work).

**Stop ticket** is in an opened ticket. Only you may stop one, and a browser on
the gateway's own machine looks like any other local program until it proves
that it is you. Unlock it once: run `agentos console --unlock` and open the link
it prints.

Your own program can use `work.status`, `work.tickets`, `work.events` and
`work.stop` ([HTTP and WebSocket API](http-api.md#github-work-work-workchanged)).
Each run is also an ordinary session named `GitHub: owner/name#number (run 1)`.
Read it there, but do not go on working in it: what people wrote on GitHub is
in its history, and your own turn may use every tool you have.

A stopped ticket posts nothing more. A reply that is already on its way to
GitHub at that moment can still appear. Only a new mention by an allowed person
opens a new ticket.

An answer that is saved but could not be posted yet, for example because you
turned GitHub work off, is posted once the setup holds again. Stop its ticket
if you do not want that. After 7 days it is given up (`reply_not_sent`).

| Stage | Meaning |
| --- | --- |
| `queued` | Waiting for a run |
| `running` | The agent is working |
| `replying` | The answer is saved and being posted. A failed attempt is repeated for up to 7 days |
| `answered` | Replied. Stays open for follow-ups |
| `needs_you` | No reply was posted, see the reason below |
| `stopped` | You ended it. With the reason `agent_changed`: the config names another agent now. A new mention opens a new ticket for that agent |

While a ticket is `replying`, its reason is the error of the last attempt. A
`queued` or `replying` ticket with the reason `repository_changed` waits: the
config names another repository now. It goes on when its own is back.

| Reason on `needs_you` | Meaning |
| --- | --- |
| `timed_out` | The run was not done after 10 minutes and was cancelled |
| `run_failed`, `no_answer` | The turn failed, or ended without text |
| `interrupted` | Three runs were lost: the gateway crashed, the setup changed, or a message got into the run's session |
| `sender_not_allowed` | Whoever asked is not on the list any more |
| `reply_not_sent` | The reply could not be posted for 7 days |
| `reply_thread_locked`, `reply_thread_moved`, `reply_not_found`, `reply_rejected` | GitHub refused the reply for good |
| `posted_as_other_account` | `gh` was signed in as somebody else at the moment of posting. The reply is at `replyUrl`: look at it |

A new mention in the thread starts another run. An ordinary restart cancels a
run at once and starts it again; that does not count as a lost run.

## When it does not start

`work.status` names one reason, and the gateway log has the same word
(`work.held`). The same check is made before every read, every run and every
reply, so a setup that stops being safe holds all three. It is not made again
when a turn that waited for a free slot begins: a change made in that time is
noticed when the model first answers, and the answer is thrown away.

| Reason | Fix |
| --- | --- |
| `disabled` | Set `work.enabled = true` and restart |
| `restart_needed` | `[work]`, `[memory.provider]`, `[auxiliary]` or `[cli_providers]` was changed since the gateway started. Restart it |
| `start_failed`, `check_failed` | The gateway log says what went wrong. Restart after `start_failed` |
| `agent_missing`, `agent_unknown` | Name an existing, enabled agent |
| `agent_is_main`, `agent_is_trading` | Use an agent of its own |
| `workspace_not_strict` | Remove `workspace_strict = false` |
| `workspace_not_dedicated` | The agent's workspace is or contains another agent's workspace, the gateway's state, the `gh` login or your home folder |
| `tools_reduced` | Your tool policy takes `list_dir` or `read_file` from the agent. The `minimal`, `messaging` and `memory_only` profiles do |
| `provider_has_own_tools` | A model that sees the ticket runs in a CLI with tools of its own: the Codex CLI, or Claude Code with `cli_providers.claude_cli.extra_args`. This looks at the agent, a router tier and the models for side tasks (`[auxiliary]`) |
| `agent_has_skills` | The list of skills is part of the prompt. Set `skills = []` on the agent |
| `external_memory` | `[memory.provider]` is set. What it recalls would be part of the prompt |
| `repo_missing`, `account_id_missing`, `nobody_allowed` | Fill in the setting |
| `gh_config_dir_missing`, `gh_config_dir_not_found`, `gh_config_dir_not_protected` | Point it at the folder from step 1, under `~/.config/gh/` |
| `own_account_allowed` | Take the agent's own account out of `allowed_users` |
| `gh_not_found` | Install `gh` where the gateway finds it |
| `safe_mode` | The gateway is [holding automatic work](gateway.md) after repeated crashes |

When GitHub cannot be read, `lastError` says why in a word. The gateway keeps
its place and tries again after a pause that grows up to 30 minutes.

| `lastError` | Meaning |
| --- | --- |
| `account_mismatch` | `gh` is signed in as somebody else |
| `not_signed_in` | The login is missing or no longer valid |
| `repository_moved` | The repository has a new name. Put it in `repo` and restart. Reading starts anew under that name: what was written between the rename and the restart is not answered, so ask again |
| `rate_limited` | GitHub asked for a pause. Reads and replies both wait for as long as it said, at least a minute, also after a restart |
| `answer_too_large` | One comment alone is larger than a call may return (16 MiB) |
| `forbidden`, `not_found` | The account may not read the repository, or it does not exist |
| `unreachable`, `timed_out` | No answer, or none in time |

## Changing code: not available yet

The config takes a `[work.change]` table, for a later release in which an
allowed person can ask for a change of the code. In this release it has no
effect: such a comment is answered like any other question, no file is changed
and nothing is published. With `enabled = true` in it, `work.status` says so:
its `change` is `blocked` with the reason `not_available`. The table is part of
`[work]`, so changing it needs your approval and a restart like the rest.

## Limits

- One repository, and only comments: not the text of a new issue, and not
  inline review comments.
- `max_runs_per_day` mentions are accepted in any 24 hours.
- A reply is not posted in a thread with 2,000 or more comments since the
  question (`thread_too_long`): the gateway cannot tell there whether it was
  posted before.
- Events and tickets are kept in the session database and not deleted.

---

[Docs index](README.md) · [Agents](agents.md) · [Approvals and permissions](approvals-and-permissions.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
