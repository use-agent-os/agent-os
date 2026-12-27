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
reads its own account's comments, so it could not hear you.

1. **Sign the account in, in a folder of its own.** Under `~/.config/gh/` the
   folder is already protected from agents' tools:

   ```sh
   export GH_CONFIG_DIR=~/.config/gh/agentos-helper
   gh auth login
   gh api user --jq '{id, login}'        # the account id for the config
   gh api users/alice --jq '{id, login}' # the id of each person who may ask
   unset GH_CONFIG_DIR
   ```

2. **Give it an agent of its own**, then put a clone of the repository inside
   that agent's workspace folder, not in place of it. Clone with a plain
   address that holds no token:

   ```sh
   agentos agents add helper
   agentos agents list                   # shows the workspace folder
   git clone https://github.com/acme/site.git <workspace folder>/site
   ```

   The agent does not update the clone. Pull it yourself, for example from a
   scheduled job.

3. **Add `[work]` to the config file** and restart the gateway:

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

   Every key is in [Configuration](configuration.md#github-work). `[work]` is
   an owner-only setting, so approve the edit with `agentos config reload`
   before you restart.

Comments written before the first start are not answered.

> **What the agent can read can end up in public.** A ticket turn can read
> every file in that agent's workspace, its `USER.md` and notes included. Use an
> agent only for this, and keep nothing private in its workspace.

## What happens with a comment

The gateway reads new issue and pull request comments every
`poll_seconds`. It then reads each comment that may matter a second time,
with its author and its last editor, and decides on that text.

| Comment | Result |
| --- | --- |
| An allowed person mentions the agent | One ticket for the thread and one run |
| An allowed person mentions it again in that thread | The same ticket, another run |
| An allowed person writes there without a mention | Context for the next run |
| An allowed person, no mention, no open ticket | `observe`: recorded as "would accept". `off`: nothing |
| Anybody else mentions the agent | Recorded as refused |
| A bot or an app mentions it, even with an allowed account | Recorded as refused |
| Somebody else edited the comment | Refused |

- People are matched by their numeric account id. A name can be given up and
  taken by somebody else.
- A mention in a code block, inline code, a quoted line or a hidden HTML
  comment does not count.
- A comment is decided once. If you forgot the mention, write a new comment.
- Mentions that arrive while a run is going are answered together in the next.

## What a ticket turn can do

It can browse folders (`list_dir`) and read files (`read_file`) inside the
agent's workspace, and nothing else, whatever the comment says and whatever
your tool policy would allow. Search, history and diffs are not covered yet.
Your own policy still wins the other way: if it takes one of the two tools
away, tickets do not start.

The turn sees the thread's title and the comments of allowed people. It does
not see the issue's description or anybody else's comments. All of it is marked
as untrusted text. Nothing written on GitHub can change a setting, answer an
approval or raise a permission.

One run may take 10 minutes. Runs go one at a time.

## What a reply looks like

One comment per run, at most 8,000 characters. Before it is posted:

- credentials the redactor recognises are masked,
- the agent's workspace folder and your home folder are replaced,
- `@names` and lines that start with a `/command` are broken with an invisible
  character, so a reply notifies nobody and starts no other bot.

The reply carries a hidden marker. After a restart or a lost connection the
gateway looks for it first, so an answer is not posted twice.

## See it and stop it

There is no console page yet. Read it over the gateway's WebSocket with
`work.status`, `work.tickets` and `work.events`, and end a ticket with
`work.stop` ([HTTP and WebSocket API](http-api.md#github-work-work-workchanged)).
Each ticket is also an ordinary session named `GitHub: owner/name#number`.

A stopped ticket posts nothing more. A reply that is already on its way to
GitHub at that moment can still appear. Only a new mention by an allowed person
opens a new ticket.

| Stage | Meaning |
| --- | --- |
| `queued` | Waiting for a run |
| `running` | The agent is working |
| `replying` | The answer is saved and being posted. A failed attempt is repeated for up to 7 days |
| `answered` | Replied. Stays open for follow-ups |
| `needs_you` | No reply was posted, see the reason below |
| `stopped` | You ended it |

| Reason on `needs_you` | Meaning |
| --- | --- |
| `timed_out` | The run took more than 10 minutes and was cancelled |
| `run_failed`, `no_answer` | The turn failed, or ended without text |
| `interrupted` | The gateway went away during this run three times |
| `reply_not_sent` | GitHub did not take the reply for 7 days |
| `reply_thread_locked`, `reply_not_found`, `reply_rejected` | GitHub refused the reply for good |
| `repository_changed` | The config names another repository now |

A new mention in the thread starts another run in each of these cases.

## When it does not start

`work.status` names one reason, and the gateway log has the same word
(`work.held`). The check runs again before every read and every run.

| Reason | Fix |
| --- | --- |
| `disabled` | Set `work.enabled = true` and restart |
| `agent_missing`, `agent_unknown` | Name an existing, enabled agent |
| `agent_is_main` | Use an agent of its own |
| `workspace_not_strict` | Remove `workspace_strict = false` |
| `workspace_not_dedicated` | The agent's workspace is or contains another agent's workspace, the gateway's state, the `gh` login or your home folder |
| `tools_reduced` | Your tool policy takes `list_dir` or `read_file` from the agent. The `minimal`, `messaging` and `memory_only` profiles do |
| `provider_has_own_tools` | The agent's model runs in the Codex CLI, which keeps tools of its own |
| `repo_missing`, `account_id_missing`, `nobody_allowed` | Fill in the setting |
| `gh_config_dir_missing`, `gh_config_dir_not_found` | Point it at the folder from step 1 |
| `own_account_allowed` | Take the agent's own account out of `allowed_users` |
| `gh_not_found` | Install `gh` where the gateway finds it |
| `safe_mode` | The gateway is [holding automatic work](gateway.md) after repeated crashes |

When GitHub cannot be read, `lastError` says why in a word, for example
`account_mismatch` (`gh` is signed in as somebody else), `not_signed_in`,
`rate_limited` or `unreachable`. The gateway keeps its place and tries again
after a pause that grows up to 30 minutes.

## Limits

- One repository, and only comments: not the text of a new issue, and not
  inline review comments.
- `max_runs_per_day` mentions are accepted in any 24 hours.
- Events and tickets are kept in the session database and not deleted.

---

[Docs index](README.md) · [Agents](agents.md) · [Approvals and permissions](approvals-and-permissions.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
