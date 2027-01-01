# GitHub work

Mention an agent in a GitHub issue or pull request comment and it answers in
that thread, once. You choose the repository, the agent and the people who may
ask. It is off until you set it up.

The agent answers from files it can read. It changes nothing and runs no
commands. With a switch of its own, an allowed person can also ask for a change
of the code: the agent writes it, a check of yours runs on it, and you read it.
Only what you approve becomes a draft pull request. See
[Changing code](#changing-code).

> **Changing code was tested with a simulated GitHub, not with the real one.**
> Begin with a repository of your own that you can afford to lose, and look at
> the first pull request yourself. Only a gateway on Linux changes code and
> checks it. One on a Mac answers questions but makes no change, and says so.

## When to use it

- People ask the same questions about a repository in its issues.
- You want an answer in the thread, not in a chat you copy from.
- Somebody asks for a small change, and you want to review a finished one.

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

This is about answers. A run that writes a change has other tools: see
[Changing code](#changing-code).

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
slot counts. A run that writes a change has a limit of its own, and its check
another. A question waits for one such run at most.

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
it prints. **Unlock this browser** in the question that **Stop ticket** asks opens a
dialog with that command and a field for the owner secret.

Your own program can use `work.status`, `work.tickets`, `work.events` and
`work.stop` ([HTTP and WebSocket API](http-api.md#github-work-work-workchanged)).
Each run is also an ordinary session named `GitHub: owner/name#number (run 1)`.
Read it there, but do not go on working in it: what people wrote on GitHub is
in its history, and your own turn may use every tool you have.

A stopped ticket posts nothing more. A reply that is already on its way to
GitHub at that moment can still appear. Only a new mention by an allowed person
opens a new ticket.

What counts is when the gateway read a comment, not when it was written. One
from just before the stop that is read only after it belongs to the new ticket:
a mention opens it, and with `accept_mode = "observe"` another comment is part
of what the next one sees. Stop that ticket too if you do not want it.

An answer that is saved but could not be posted yet, for example because you
turned GitHub work off, is posted once the setup holds again. Stop its ticket
if you do not want that. After 7 days it is given up (`reply_not_sent`).

| Stage | Meaning |
| --- | --- |
| `queued` | Waiting for a run |
| `running` | The agent is working |
| `replying` | The answer is saved and being posted, or a change you approved is being published. A failed attempt is repeated for up to 7 days |
| `answered` | Replied. Stays open for follow-ups |
| `needs_you` | No reply was posted, or a change waits for you: see the reason below |
| `stopped` | You ended it. With the reason `agent_changed`: the config names another agent now. A new mention opens a new ticket for that agent |

While a ticket is `replying`, its reason is the error of the last attempt. A
`queued` or `replying` ticket with the reason `repository_changed` waits: the
config names another repository now. It goes on when its own is back, and a
saved answer is then posted at once.

After a repository was **renamed**, its tickets of the old name wait like this
too, and that name does not come back. Stop them, and ask again under the new
name where an answer is still wanted.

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

## Changing code

Somebody on a list of yours writes a line in an issue that starts with the
agent's name and `change:`

```text
@agentos-helper change: serve on port 8080
```

The agent writes the change in a copy of the repository, with tools for files and
nothing that starts a program. Your own check runs on the result, closed off from
the machine and the network. Then the ticket waits for you. Only what you approve
is published, as a **draft pull request from the agent's own fork**. Nobody but you
can approve, and the agent never merges.

Say in that comment what is wanted. As for an answer, the agent sees the title and the
comments of allowed people, not the text of the issue.

Without the colon it is a question. While `[work.change]` is off, which it is until you
switch it on, it is a question too.

Such a line is refused in a pull request (`change_in_pull_request`), from somebody who may
only ask questions (`change_not_allowed`), and over your daily limit
(`change_daily_limit`). The **GitHub** page lists it under Decisions. Nobody is told in the
thread. In a closed or a locked issue it is taken like in any other, and in a locked one
GitHub refuses only the reply at the very end (`reply_thread_locked`), when the pull
request is there already.

### What you need

On the gateway's machine: Linux, `git`, and `bubblewrap` with `systemd` in your own
user session, which close the check off. The service that `agentos gateway install`
makes belongs to your user, so it will do. A gateway on macOS, on Windows, in a
container without a user session or in a system service cannot run a check. It goes on
answering questions, and a ticket with such a request says why it waits
(`cannot_confine`).

`bubblewrap` also has to be allowed to do its work. If it is, this prints nothing:

```sh
bwrap --unshare-all --ro-bind / / true
```

On Ubuntu 24.04 it fails. A program needs an AppArmor profile for that there, and the one
for `bwrap` is only in the package `apparmor-profiles`: Ubuntu took it out of the ones it
switches on, as some Flatpak apps could not save files with it. Switch it on yourself:

```sh
sudo apt install apparmor-profiles
sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

On GitHub:

- **The agent's own account**, the one it answers with. It needs no write access to
  your repository. It pushes to its fork, so a stranger's rights are enough.
- **A fork.** The gateway makes it at your first approval, with the default branch
  alone. Forking has to be allowed for the repository, and GitHub gives an account one
  fork of all repositories that come from each other: if it has one of a relative of
  yours already, publishing ends with `publish_fork_refused`.
- **The scopes of its login.** `gh auth status` lists them, with `GH_CONFIG_DIR` set to
  the agent's folder. It needs `repo`, which `gh auth login` asks for anyway, and
  `workflow` as soon as a workflow file is among what is pushed. That happens without
  the agent touching one: the repository changes its workflow after the fork was made,
  and the next push brings that along.
  Publishing ends with `publish_workflow_refused` then. Sign it in with both:

  ```sh
  GH_CONFIG_DIR=~/.config/gh/agentos-helper gh auth login --scopes workflow
  ```

- **Draft pull requests.** Not every plan of GitHub has them for private repositories.
  Without them every publication ends with `publish_refused`, after the change was
  written and paid for.

### Switch it on

1. [Set the agent up](#set-it-up) for answers first, and let it answer one question.

2. **Add a table to the config file**, after `[work.github]`:

   ```toml
   [work.change]
   enabled = true
   allowed_users = [{ id = 7654321, login = "alice" }]
   check_command = ["make", "test"]
   ```

   Everybody in `allowed_users` has to be in `[work.github] allowed_users` too: that list
   alone lets nobody ask for a change. `check_command` is required. It is a list of
   arguments and no shell line, it runs in the changed files, and it has no network. What
   it needs besides them, such as a virtual environment, goes into `check_read_paths`, and
   can be read there and not written. Everything in such a folder can be read, a `.env`
   file too.

3. **Approve and restart**, as for the rest of `[work]`: `agentos config reload`, then
   `agentos gateway restart`.

4. **Ask for something small in an issue.** The ticket on the **GitHub** page goes from
   "The agent is working" to "A change is ready for you to look at", with **Review
   change**. If changes are held, the page says so under **Needs you**, with the reason and
   what to do.

A check starts with little. `HOME` is an empty `/tmp`, and `PATH` has the folders of the
system only, so name a tool in a virtual environment by its whole path, such as
`/srv/site/.venv/bin/pytest`. It gets half of the memory that is free when it
starts, 4 GiB at most, and up to 512 processes and threads. A file may have 1 GiB.

The other keys are limits: how long a run and a check may take, how many
requests are accepted in a day, how large a change may be. All of them are in
[Configuration](configuration.md#changes-of-the-code).

### What you decide

The ticket is `needs_you` with `change_ready`, and **Review change** shows the files,
how the check ended and every text for GitHub, word for word. You can

- **approve** it: exactly this commit, into this repository, with these texts. If any
  of it differs later, nothing is published and you are asked again,
- **ask for changes** in your own words, which starts another run,
- **discard** it.

Look at the files as you would at those of a stranger. The issue, the comments and the
repository can hold text that is meant to lead the agent, and the check runs what the
agent wrote: a check that passed says that your command ended well, and no more.

### What becomes public, and when

| When | What |
| --- | --- |
| Before you approve | Nothing, not even the fork |
| After you approve | The fork, one branch `agentos/issue-…` with the commit on top of your repository's own history, a draft pull request with the title of the issue, how the check ended and the agent's summary, and a comment in the issue with the link and the same summary |
| After a later request, approved again | Another commit on the same branch, and another comment. The pull request keeps its title and text |

Questions in other threads are answered as before. One in the thread of a change waits as
long as that change is ready for you, or approved and not published yet.

Your own words in **Ask for changes** are not posted. But the agent reads them and may
repeat them in a text or a file, so write nothing private there. The output of the check
is not posted either, only how it ended: that it passed, that it failed and with which
exit code, that it was stopped, or that it could not be started. The commit names the
agent's account as its author, and that an AI agent wrote it.

### What cannot be taken back

- **A commit that was pushed stays in the fork**, also after a discard or when you stop
  the ticket. You can delete the branch or the fork on GitHub yourself, but whoever has
  the commit's id may still find it there.
- A stop while a publication is under way ends it at the next step. What was sent by
  then stays, and the page says what that is as far as it is known.
- Comments and the pull request stay until somebody deletes or closes them on GitHub.
- A pull request can start the repository's own automation, by its rules for forks.
- Once the pull request is closed or merged, no change of that ticket goes into it. Open
  it again, or stop the ticket and ask again.

An approval holds for 7 days, whatever keeps the change from being published: GitHub
cannot be reached, changes are held, or the gateway is off. After that you decide again.
While all of GitHub work is held nothing is given back to you either: that comes as soon as
the hold is over.

### Switch it off again

Set `enabled = false` or take the table out, then `agentos config reload` and restart.
From the reload on nothing more is written or published, and what is asked for after the
restart is a question again. This becomes of what was under way:

| What there is | What becomes of it |
| --- | --- |
| A request whose change was not finished | It waits (`change_held`) and goes on if you switch changes on again. Nobody is told in the thread. Stop its ticket if it should not |
| A change that is ready for you | You can still read it and discard it, not approve it. Questions in its thread wait until you have discarded it |
| A change you approved that is not published yet | Nothing more is sent. Switched on again within 7 days of your approval, it goes out. After them it is ready for you again (`publish_not_done`): discard it. To end it at once, stop the ticket |
| A published change | Its pull request stays as it is on GitHub |

### What nobody has tried on the real GitHub

GitHub's documentation leaves these open. The gateway takes them for granted, and this
is what you would see if they are wrong:

- **A second open pull request from the same branch is refused.** If GitHub's answer gets
  lost and its list is late as well, the gateway counts on that. Else there would be two
  drafts: close one.
- **A refusal is final.** Right after a push GitHub may not know the new branch yet and
  say no. The change is given back to you with `publish_refused`. Approve it once more.
- **A limit says that it is one**, by its text, a `Retry-After` header or its type. One in
  other words counts as a refusal: approve again later.
- **The repository allows drafts**, as said above.

### Old versions

The lines of a version that was discarded or replaced can be read for 30 days. They go
only once GitHub has dated a comment after that too, so a clock that is ahead deletes
nothing. A version that was approved once is never deleted, as it may be public. Nor is
one that the next version of an open ticket starts from. All of it lies in
`work/repos` under the gateway's `state_dir`, a folder for each gateway. If you run
`git gc` there yourself, old lines stay on the disk after the page has stopped showing
them. If you delete it, tickets with a change end with `change_commit_gone`: stop them
and ask again.

### When no change is made

While changes are held, a request waits (`change_held`) and goes on by itself
afterwards. Questions are answered meanwhile, also in the same thread. The ticket says why,
and what to do once you open it. `work.status` names the reason in `change`. Of the reasons
below, all but `disabled`, `not_available` and `repository_changed` are yours to end: the
GitHub page says so at its top while a ticket waits, Home, the Inbox and the macOS app
list it once, and the app notifies you.

| Reason | Fix |
| --- | --- |
| `disabled` | It is switched off: set `work.change.enabled = true` |
| `not_available` | The gateway is of a release that has the setting and cannot change code yet. Update it |
| `change_nobody_allowed`, `change_user_cannot_ask` | Fill in `allowed_users`, and put everybody in it into `[work.github] allowed_users` as well |
| `check_command_missing`, `check_path_refused` | Name the check. A folder in `check_read_paths` is missing, protected, or holds your home folder or the gateway's own |
| `change_tools_reduced` | Your tool policy takes one of the five file tools away: `read_file`, `list_dir`, `write_file`, `edit_file`, `apply_patch` |
| `git_not_found`, `cannot_confine` | Install or allow what is missing: see [What you need](#what-you-need). The gateway's log has what `bwrap` said, under `work.changes_held`. It looks again every ten minutes or sooner, without a restart |
| `repository_changed` | The config names another repository than the ticket's |

| Reason on the ticket or the change | Meaning |
| --- | --- |
| `change_ready`, `change_discarded` | It waits for you, or you discarded it |
| `change_not_allowed` | Whoever asked may ask questions, but not for a change |
| `timed_out` | The run was not done after `run_timeout_minutes`, 20 by default. The 10 minutes above are for an answer |
| `no_change`, `change_too_large` | The run changed nothing, or more than your limit or 100 files |
| `change_has_link`, `change_has_submodule`, `change_has_repository`, `change_has_special_file`, `change_has_binary`, `change_has_lfs_pointer`, `change_has_forbidden_name`, `change_path_too_long`, `change_not_reviewable` | A part of it cannot be shown to you as text, so none of it is offered |
| `fetch_failed`, `repository_too_large` | The repository could not be fetched, or has more than 50,000 files, 1 GiB in one version or 2 GiB of history |
| `change_check_not_confined` | The check could not be closed off, three times |
| `change_put_back` | The run was cut off. It starts again by itself, unless you stopped the ticket |
| `change_commit_gone` | The commit is not in the gateway's folder any more |
| `change_public_unknown` | GitHub did not say what of the ticket is public already |
| `change_pull_unusable`, `publish_pull_closed` | No change can go into the ticket's pull request: it is another account's, its fork is gone, or it is closed |
| `publish_branch_moved` | Somebody else pushed to the branch |
| `publish_fork_refused`, `publish_refused`, `publish_workflow_refused` | GitHub refused the fork, the push or the pull request, or the login lacks `workflow` |
| `publish_login_unusable` | The name of the agent's account cannot be used in an address |
| `publish_not_as_approved` | It would not have been what you approved |
| `publish_not_done` | It did not work for 7 days |

The console has the next step for each of them.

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
