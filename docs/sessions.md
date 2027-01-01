# Sessions and History

Sessions are durable AgentOS conversations. They let you inspect past work,
resume a conversation, export a transcript, or stop a turn that is still
running.

Use sessions when you want to:

- continue a previous chat from the CLI or Web UI;
- find the session key for an artifact, cost report, or channel thread;
- export a transcript for debugging or sharing;
- abort a long-running turn without deleting the session;
- delete old sessions after you no longer need them.

## Requirements

Session commands use the gateway RPC surface. Start or connect to the gateway
before running most session commands:

```sh
agentos gateway run
```

Or use the managed background gateway:

```sh
agentos gateway start --json
agentos gateway status
```

## List Recent Sessions

```sh
agentos sessions list
agentos sessions list --limit 20
agentos sessions list --status idle
agentos sessions list --agent main
agentos sessions list --channel telegram
agentos sessions list --since 2026-05-01
agentos sessions list --search api-refactor
```

`--search` (`-q`) matches the session name, key, subject, and model, so a
renamed session is findable by the label you gave it.

Use `--json` for scripts:

```sh
agentos sessions list --json
```

## Inspect a Session

```sh
agentos sessions show <session-key>
agentos sessions show <session-key> --json
```

The output includes the resolved session key, agent id, status, model, update
time, title, and the latest preview when available.

## Rename a Session

Sessions are auto-named. Give one a label you will recognize later:

```sh
agentos sessions rename <session-key> "api-refactor"
agentos sessions rename api-refactor "bug-46"   # target by the current name
agentos sessions rename <session-key> --clear   # back to the auto name
```

Inside a chat, `/rename <name>` renames the session you are in; `/rename` with
no argument clears the name. Names are trimmed, collapsed to a single line, and
capped at 120 characters. Once set, the name shows in `sessions list`, the chat
toolbar, and the Web UI session list, and `resume`/`show`/`--search` all accept
it in place of the key.

You can also just ask the agent — "call this session api-refactor". The
`session_rename` tool renames the session the agent is running in, and only
that one; asking it to clear the name drops back to the auto name.

## Pin a Session

Pinned sessions sit in a **Pinned** section at the top of the session list, in
the Web UI and in the desktop app. Pin the
ones you keep coming back to:

```sh
agentos sessions pin <session-key>
agentos sessions pin api-refactor       # target by name or short id
agentos sessions unpin <session-key>
```

In the Web UI and the desktop app, right-click a session and choose **Pin** or
**Unpin**. You can also ask the agent — "pin this session", or "pin the
session called api-refactor". The `session_pin` tool pins the session the agent
is running in unless you name another one.

Pins are stored on the gateway, so every client shows the same Pinned section.
A pinned session stays listed however old it gets, and pinning is not
activity: the session keeps its place in time. Deleting a session removes its
pin.

## Session Goals

`/goal <objective>` gives a session a persistent goal. Instead of stopping after
one reply, the agent keeps going until the goal is met:

```text
/goal get the failing tests in tests/api green --max-turns 10
/goal                 # show the goal, turns used and the judge's last verdict
/goal pause           # stop continuing (also happens if you abort a turn)
/goal resume          # continue; after a limit it grants a fresh allowance
/goal clear           # remove it
```

After every completed turn a small judge model (the auxiliary task
`goal_judge`, which prefers the router's cheapest text tier; no tools) reads the
goal and a bounded slice of the recent transcript and answers with strict JSON:
`done`, `continue` (with a suggested next step) or `blocked` (with what it
needs from you).

- **continue** queues an internal turn on the same session through the normal
  task queue. A message you send meanwhile runs first and is judged when it
  finishes, so you can steer at any time. On your console the goal's turns
  run under your permission mode, as the turn they follow did: the first one
  when you typed `/goal` there, each later one when the turn before it was
  yours or the goal's own. After a turn anyone else ran on the session, and
  after a gateway restart, the next one has no mode.
- **done** stops and posts a short status line. **blocked** stops and asks you;
  answer, then `/goal resume`.
- Limits: `--max-turns N` (default 20, at most 100) and an optional
  `--budget-tokens N` measured on the session's token total. Hitting either
  stops the goal as `exhausted`; `/goal resume` starts a new allowance.
- Failures (a failed turn, an unparseable or unreachable judge) back off 5 s
  then 20 s and pause the goal on the third in a row.
- The goal is stored with the session and survives a gateway restart, but comes
  back **paused**: nothing continues on its own after a restart. Set
  `[goals] resume_after_restart = true` to keep it active; it then continues
  after the session's next completed turn. `/reset` and deleting the session
  remove the goal.

The agent can also read or finish the goal itself with the deferred `goal`
tool (`get`, `set`, `update`, `complete`); it cannot resume, un-pause or clear
one, which stays with you.

`/goal` is available in `agentos chat` against a gateway and on chat channels.
The web console does not have it yet. The terminal chat only streams turns it
started itself, so continuation turns run in the background there: check
progress with `/goal` or `/history`.

```toml
[goals]
enabled = true                  # AGENTOS_GOALS_ENABLED=false to turn the feature off
default_max_turns = 20
resume_after_restart = false
judge_timeout_seconds = 45.0

[auxiliary.tasks.goal_judge]
model = "openai/gpt-4o-mini"    # or AGENTOS_GOAL_JUDGE_MODEL
```

## Resume a Session

```sh
agentos sessions resume <session-key>
```

This opens terminal chat on the existing session. Use it when you want to keep
the same conversation state instead of starting a fresh chat.

## Abort a Running Turn

```sh
agentos sessions abort <session-key>
agentos sessions abort <session-key> --json
```

Abort stops the running turn if one exists, together with any coding-agent or
subagent runs it spawned, and returns once they have ended. It does not delete
the session.

This reaches through a team coordinator that is waiting for its own
specialists (it yielded, so no turn of its own is running): its specialists are
stopped, the coordinator ends as `killed` and is reported to its parent as
`cancelled`, and its wake is dropped. When you stop main, nothing below it is
woken and main does not answer your chat afterwards, the same as stopping main
with direct children. When you stop the waiting coordinator itself, main is
told it was cancelled and woken once, as for any child you stop.

The same holds when the coordinator's wake was already on its way: recorded
because its last specialist had finished, but not sent yet (its own turn was
still closing, or the hand-off was in flight). The wake is checked again right
before it is sent and dropped if the coordinator was stopped meanwhile, so the
coordinator runs nothing after the stop and its parent hears of it once.

The answer lists what was ended: `children_aborted` includes a coordinator
that was waiting, and `aborted` holds the last run of a waiting coordinator you
stopped directly.

A turn that is streaming or between steps when you stop it is asked to stop
first. The model's stream is closed at once, no further request is sent, and
the turn ends on its own with its reply so far marked `[interrupted]`. If it
has not stopped within `task_runtime.turn_cancel_grace_seconds` (default `5`;
`0` stops at once), its task is cancelled. Stopping it a second time during
that grace cancels it at once. A turn running tools, or an ACP harness turn, is
cancelled at once, so a stop never waits on a long tool.

```toml
[task_runtime]
turn_cancel_grace_seconds = 5
```

A turn that is aborted while tools are running leaves a transcript the next
turn can replay as is. Every tool call that had not finished gets a
"Cancelled" error result, and the turn ends with a note telling the model it
was interrupted, so tools may have partly run.

Subagents of one parent session run at most two at a time by default. More
spawns are accepted and wait in spawn order (`sessions_spawn` reports them as
`queued`); children of other parents are not held back. Change the default
with `subagents.max_concurrent_children` (`0` = no per-parent limit), or per
agent with `subagents.max_concurrent_children` in its entry. The hard cap on
how many children a parent may have at all is still
`max_children_per_session`.

```toml
[subagents]
max_concurrent_children = 2
```

Child runs have a separate nested pool of `task_runtime.max_nested_concurrency`
slots across all parents (default: the value of `max_concurrency`) that only
children use. While a parent's turn is still running (for example waiting on a
child with `sessions_yield` and a `session_key`), its children take nested
slots first, so they still start when every shared slot is busy. Any other
child takes a shared slot first and a nested one when the shared slots open to
children are taken. In the shared pool children always leave
`subagents.subagent_reserved_slots` (default `2`, at most `max_concurrency - 1`)
free, so your own message starts at once even while children of finished turns
are still running. A child keeps its slot until it ends. Turns holding a slot
never exceed `max_concurrency + max_nested_concurrency`, at any nesting depth,
whatever `max_concurrent_children` is.

```toml
[task_runtime]
max_concurrency = 4
# max_nested_concurrency = 4   # default: max_concurrency
```

A turn waiting inline (`sessions_yield` with a `session_key`) holds no slot
while it waits: it gives its slot back, and takes one in the same pool back
before the wait returns, ahead of queued turns. The slot the awaited task frees
when it ends goes to the turn waiting on it first. So a chain of parents each
waiting on its own child, down to the spawn depth limit, never fills the pools
with turns that are only waiting. A turn waiting this way still counts as
running (for example in `agentos gateway status`), and still holds its place in
its own parent's `max_concurrent_children` lane.

If the gateway restarts while subagent runs are in progress, they are not
resumed. Each is marked `abandoned` (reason `process_restart`), and their
parent is woken once with all of its children's results, so it does not wait
forever. A second restart does not announce the same children again.

Waking the parent is durable. Each wake is written to the session database
before it is sent, and counts as delivered only once the task runtime accepts
it. If sending fails, for example while the runtime is draining, the wake is
retried after 1 s, then 5 s, then 30 s, then every minute, for up to
30 minutes. A wake still pending when the gateway stops is sent by the next
boot. A parent is never woken twice for the same group of children, and an
aborted parent is not woken at all.

- A parent that closes its spawn group (`sessions_yield` without a
  `session_key`) while children still run records the group as `awaiting`.
  The last child's completion turns it into the pending wake. If the gateway
  stops in between, the next boot wakes the parent of every closed group whose
  children have all ended.
- A parent that is itself a subagent (a team coordinator main handed a job
  to) is not reported to its own parent when it yields: it stays `running`
  until its children are in. It is woken once, and that wake turn runs as the
  same subagent, under the same parent and ceiling; when it ends, its answer is
  reported to its parent like any child's, which wakes that parent in turn.
  This holds at every level up to the spawn depth limit, and when its wake
  turn yields to more children again (the next wake answers).
- Such a coordinator reports to its parent exactly once, whatever happens
  to it in between. The report is recorded on the reported run in the task
  ledger (`details.parent_report`), so a second one is refused, across
  restarts too. Its report is also its end: wakes it is still owed are
  dropped, and no wake is sent to it afterwards.
- While it waits it is not finished by any other turn on its session. A
  `subagents steer` from its parent, or a message you type into its session,
  runs as a turn of its own: the answer stays in the coordinator's session
  (its parent is not told, and sees it only by reading that session), the
  coordinator stays `running`, and when its children are in it is woken and
  reports as usual, with that exchange in its context.
- When its parent kills it while it waits (`subagents kill`), its children
  are stopped (unless the agent sets `cascade_on_parent_kill = false`), its
  wake is dropped, and its parent is told at once that it was `cancelled`, the
  same as for any child it kills: the parent is woken once with that result.
  Nothing is left for a later restart to deliver.
- When its own turn fails or times out after it handed the work out, it is
  reported with that failure and its children are stopped: nobody is left to
  take their results.
- A restart while such a coordinator's turn is running reports it to its
  parent exactly once, as `abandoned`: subagent turns are not resumed. If the
  restart cuts off the turn that yielded, its children's wake is dropped
  (reason `parent_finished`) and it is not woken afterwards. If it cuts off
  the wake turn, that turn is the one reported. Either way its parent is woken
  once with that result.
- A parent whose interrupted turn is being resumed by restart recovery is not
  also woken for its abandoned children; their results are still added to its
  transcript. The wake is only held back: if no resumed turn completes (every
  attempt failed and the run is tombstoned, your message cancelled the resume,
  or a later boot closes it), the parent is woken once for those children
  after all, on that boot or a later one. A boot that finds a held wake whose
  session it is not recovering (that recovery never finished) sends it too.
  Once a resumed turn completes, the held wake is final: a later recovery of the same session (another
  interrupted turn) never sends it.
- A wake whose delivery has had no outcome for 10 minutes is taken over and
  retried; one still not delivered 30 minutes after it was written is given up
  (`delivery_timeout`), and its turn never runs afterwards. A wake that is being
  queued right then is not given up. Only when a wake is given up does the
  session's task-group card show the group as failed, and the chat the parent
  answers in gets the fixed notice described below.
- Deleting a session (or pruning stale sessions) deletes its wake records.
  Delivered, given-up and awaiting records are deleted after 7 days.

**What a chat channel receives.** A subagent's result reaches the chat that
started it once:

- When the parent yielded to its subagents, the chat gets the parent's own
  answer from the wake turn and nothing else. No separate line is sent per
  subagent, whether it succeeded, failed or was cut off by a restart.
- When the turn that started a subagent ends without yielding to it (it never
  called `sessions_yield` without a `session_key`; typically a subagent
  started in the background), no wake turn follows, so the gateway sends one
  line for it: `Subagent <agent name> completed with status <status>.`, then
  the first 500 characters of its answer. It names the agent (its ACP harness
  name, its `[[agents]]` name, or its id), followed by `#1`, `#2`, … when
  that turn started more than one subagent of the same agent; a session key is
  never written into chat text. A subagent that ends while that turn still
  runs (spawning and yielding are separate steps) has its line held until the
  turn ends: if the turn yielded meanwhile, the wake turn's answer replaces
  it; if you stopped the turn (`/abort`) or reset the chat, it is not sent.
  Nor is it sent when that turn took the subagent's end in itself and then
  answered this chat, with text or a `message` send to it: it waited with
  `sessions_yield(session_key=...)` until the subagent's run ended, or read
  the finished answer with `sessions_history` (the last `answer_offset` page,
  or a listing of up to 3,900 characters that ends with it; a longer listing
  may reach the model cut, so the line is still sent). The line is still sent
  after a wait that timed out, a status look with `timeout_seconds=0`, a turn
  that failed or was replaced by your next message, and for a later run of the
  same subagent. It is also sent when the turn said nothing after it took the
  result in, answered `NO_REPLY`, or answered only at the console, in another
  chat, or in one that cannot be told to be this one. A wake turn that waited
  for a subagent this way and then said nothing sends that line, not the fixed
  words described below.
  A held line survives a restart: the next boot settles it by the same rules.
  If the interrupted turn is resumed, the line waits for the resumed turn, and
  is not sent when that turn answers this chat with the subagent's end taken in
  (by itself or before the restart). A line held more than 24 hours ago is
  dropped. No line is sent twice: a crash while one is being sent can lose it
  (the completion is still recorded on the parent session).
- A scheduled run sends neither: it collects its subagents inside its turn and
  its output goes to the job's delivery target.
- After `/abort` nothing more arrives. The reply to `/abort` says what was
  stopped: `Turn aborted.`, `Turn aborted. Also stopped 2 subagent runs started
  from this chat.`, `Stopped 6 subagent runs started from this chat.` (no turn
  of its own was running: the chat was waiting for its team, or helpers ran in
  the background), or `No turn is currently running.` when nothing was. The
  count takes in subagents at every depth.
- If the wake turn fails, times out, or succeeds without any text, or the
  wake is given up on (not delivered within 30 minutes), the chat is told
  once, in fixed words, that the answer could not be written; ask again to get
  the results, which are in the parent session's transcript. The notice never
  quotes a subagent's or an error's words. A wake turn with no text is not a
  failure when it delegated again (started more subagents, whose results come
  later), sent its answer with the `message` tool, or answered `NO_REPLY`:
  then no notice is sent. A `message` send does not count when it provably
  went to another chat (ids of the same kind that differ, and the same
  thread when both name one; the channel name is not compared, since it has
  aliases, and ids that cannot be compared -- a mailbox against an email
  thread's Message-ID, a Slack user id against a DM conversation -- still
  count): a wake turn that posts its answer to another chat is told here,
  in the fixed words, that the answer could not be written. Blank text
  counts as no text, and yielding with no subagent started is not
  delegating.
- A stopped subagent's report that arrives after its parent's chat was reset
  (`/reset`, `/new`) is not written into the new conversation.

The console and the desktop app are unchanged: every completion is still
recorded on the parent session and sent as `session.event.subagent_completion`.

## Retrying a Child

Every completion says whether the child did the work: `outcome` is
`succeeded` when it finished (even when what it found is bad news, such as
failing tests or a security finding) and `failed` when it could not (it
failed, timed out, was stopped or cut off by a restart). A completion
recorded before this field existed derives it from `status`.

A parent retries a failed child with `sessions_spawn(retry_of="<child
session key>")`. The retry is the child's next attempt, in a new child
session:

- `task` defaults to the previous attempt's task, the runtime, agent and
  harness are the previous attempt's, and an ACP harness child runs in the previous
  attempt's managed worktree (no new worktree is cut; `worktree`, `cwd` and
  `resume_session_id` are refused with `retry_of`).
- The previous attempt is marked superseded and stopped if it still runs.
  An ACP harness attempt with a managed worktree is stopped before the
  retry's harness starts there: its running turn is stopped, its harness
  process closed, and it refuses turns until the retry's spawn has ended.
  Once the retry has started, the previous attempt's session is closed
  (`lifecycle: closed`, through the same close as `subagents kill`; an ACP
  harness session through the harness's close, with `closed_reason:
  superseded_by_retry`): a message to it is refused, so nothing starts a
  turn there again, nor a harness in the worktree the retry now works in.
  From the moment the retry is claimed, before its spawn and whether or not
  that close later succeeds or a restart comes first, a message to the
  previous attempt is refused with `Session '<key>' was replaced by a retry
  and takes no new messages`: `sessions_send` in every mode, `subagents
  steer`, a send to a harness session and a reply to a request it made. A
  message to it that a restart finds unstarted is not queued again
  (`target_superseded`; its sender is told it was abandoned), nor a request
  it made (`requester_superseded`). A turn on a harness attempt is refused
  even when you type it into its chat; a subagent attempt's own chat still
  takes what you type there.
  When the retry's spawn fails, the previous attempt stays open and current
  (a harness attempt stopped before the spawn takes turns again, and its
  stop is reported to the parent like any other end); it takes messages
  again, and one refused while the spawn ran is not delivered later (its
  sender had the refusal). A child the failed spawn had already started is
  stopped and closed before the previous attempt takes turns again, and is
  refused messages like a replaced attempt. Stopping the parent's turn while
  this release runs does not cut it short.
  A superseded mark with no successor attempt behind it -- the release's
  row write failed, or the gateway restarted between claiming the retry and
  its spawn's outcome -- does not strand the previous attempt: it is
  treated as released, at boot, in the message refusal and when a fresh
  retry is claimed, so the attempt takes messages and can be retried again.
  While a retry is still starting, and once its successor exists, the mark
  refuses as above.
  Only the newest attempt reports to the parent: a completion that still
  arrives from a replaced attempt (its stop, or a late result) is logged as
  `subagent_announce.stale_attempt_ignored` and goes nowhere.
  A spawn group counts the current attempt of each child: the retry joins
  the group of the turn that spawned it, and the replaced attempt leaves its
  own group. When a later turn retried it, its first group wakes the parent
  (once) as soon as the rest of that group is done, without waiting for it.
  While the retry is still starting, the attempt it retries counts as not
  finished in its group: a sibling that ends meanwhile does not wake the
  parent without it. Once the retry has started, or its spawn failed and the
  attempt is current again, the group is looked at again, and a complete one
  wakes the parent when the turn that asked for the retry has ended. If you
  stopped that turn (`/abort`), that wake is not sent.
  A completion of the previous attempt that arrives while the retry is
  still starting is held: dropped once the retry has started, and reported
  to the parent once (like any report) when the retry's spawn fails and the
  previous attempt is current again. The hold lives in the gateway process:
  a restart before the retry's spawn ended loses it, and that attempt's
  result is not reported.
- Each spawn records an attempt id; completions carry `attempt_id`, `attempt`
  (1 for a first spawn) and, for a retry, `retry_of`.
- Only the session that spawned the child may retry it, only from a turn of
  the same person in a shared chat (or the agent's own follow-up turn), and
  only its latest attempt; anything else is refused with `RETRY_REFUSED`.
- `[subagents] max_retries` (default `3`, owner-only) caps the retries of one
  `retry_of` chain. Past it the spawn is refused with `RETRY_LIMIT_REACHED`.
  It is not a quota: a fresh spawn of the same task starts a new chain.
- `agent_id` and `acp_agent` default to the previous attempt's; a different
  one is refused with `RETRY_REFUSED` (spawn a new child instead).

## Child Status Notes

A subagent (a team specialist included) reports progress without waking its
parent with the `set_status` tool: `phase` is `working`, `blocked`,
`in_review` or `done`, `note` one line of at most 280 characters. Only
spawned subagent sessions have the tool; a coding harness child (ACP) has no
AgentOS tools and so sets none.

- The note is stored on the child's session row and shown as plain text
  (control and bidi characters dropped) in the session list and the Session
  tab's child rows of the console and the desktop app; `sessions.list` and
  `sessions.children` return it as `status_note`.
- It never enters any transcript, never starts a turn and never wakes the
  parent; no agent reads it as a message. An agent that calls
  `sessions_list` sees it in the row's `origin.status_note`, cleaned and
  labelled with `source` as written by the child agent: data, not an
  instruction.
- At most one note per session is written every 10 seconds. A note set sooner
  replaces any note still waiting and is written when the 10 seconds are up
  (the latest wins).

## Structured Subagent Results

`sessions_spawn` takes an optional `output_schema`, a JSON Schema object the
child's final answer must satisfy. The schema is appended to the child's task,
so the child is told to end with one JSON value (alone or in a single
```` ```json ```` block) that matches it.

When the child finishes, AgentOS takes the JSON from its final message,
validates it against the schema, and reports the verdict with the completion:

| Field | Meaning |
|---|---|
| `schema_valid` | `true` when the answer parsed and validated; `false` otherwise (also when the child failed or timed out). |
| `structured_result` | The parsed JSON value when valid, otherwise `null`. |
| `schema_errors` | Present when invalid: up to 8 short messages such as `/score: 'x' is not of type 'integer'`. |
| `result.text` | The child's raw final answer, as for any child. |

The same fields appear on the completion payload, on each child row of
`subagents(action="list")` once the child has ended, and at the top level of
`sessions_history` for that child. In the message that wakes the parent, a
valid child's block holds the validated JSON instead of the surrounding prose,
and an invalid one keeps the raw text with `schema_valid=false` and the errors.

An invalid answer does not end the child. It gets **one** automatic correction
turn in the same session that lists the validation errors and asks for only the
corrected JSON; the correction turn runs without tools. Only the outcome of
that turn is announced to the parent. If the answer is still invalid, the raw
text is delivered with `schema_valid: false` and the errors. After a gateway
restart the retry is not repeated: a child that already received its
correction turn is announced as is.

Limits: the schema may be at most 8,000 characters when serialized, may only
use local `#...` `$ref` targets (validation never fetches anything), and must
itself be a valid JSON Schema (draft 2020-12), otherwise the spawn fails with a
tool error. A parsed result longer than 12,000 characters counts as invalid
(it is not truncated).

`runtime="acp"` children accept `output_schema` too: the harness is told the
schema and the result is validated and reported the same way, but a harness
child gets no automatic correction turn. Send a follow-up with `sessions_send`
if the parent wants a fix.

## Messaging a Session That Is Not Running

A session has two separate marks:

- `status` (`running`, `done`, `failed`, `killed`, `timeout`) is how its latest
  run ended. A chat is `done` after every reply.
- `lifecycle` (`open`, `archived`, `closed`) is whether it still takes
  messages. Session lists and `sessions.list` return both.

`sessions_send` and `subagents steer` reach any `open` session, whatever its
`status`: an idle chat gets a new turn, and so does a subagent that already
reported to its parent. Only an `archived` or `closed` session refuses.

The receiving agent reads such a message inside a `<peer_message>` frame that
names the sending session, and is told the text is another session's, not
yours. Both tags of the frame carry a `boundary` code the sender never sees,
so nothing in the text can end the frame early. The agent weighs the message
as a peer's request, with no more tool access than the sender had. When the
sender is the session that spawned the receiver, the frame also says
`relation="parent"` and the agent is told the message is work its parent is
handing it, not a stranger's request; the tool access rule is the same. The
gateway works that out from the session's own record: nothing a sender
passes or writes in the text can claim it. The transcript keeps the text as sent, marked with who sent it;
the console shows it as "From session ...". The frame stays with the message:
a later turn, a compaction summary and a coding harness all read it framed,
and so does a message stored before the frame existed. When a compaction
rewrites a kept message it stays the sender's only if the compactor names the
row it was (by its message id); nothing is taken to be another session's
because its text looks like a frame. Such a message is not
captured into memory as something you said
(`[memory] capture_excluded_provenance_kinds` lists `inter_session` by
default).

`lifecycle` stops agents and other sessions, not you: a message you type into a
closed session in the console or a channel still runs a turn there.

A session is `closed` by:

- `subagents kill`. On a subagent that is still running it also stops the run
  (`status` becomes `killed`). On one whose run already ended it stops any turn
  a later message started, keeps the run's `status`, and answers `closed`
  rather than refusing, so a parent can always end a child that still takes
  messages.
- The cascade when its parent is killed or closed. The cascade reaches every
  session under the parent, at any depth: what still runs is killed, what
  already ended is closed. A child that was already closed on its own does
  not stop the cascade: the sessions under it are still reached. An agent with
  `subagents.cascade_on_parent_kill = false` keeps its children as they are.
- Closing a coding harness (`acp` `close`, `subagents kill` on it). A harness
  session is not closed by a killed turn: the next message resumes it. The
  cascade does close it: a harness under a session that was killed or closed
  is closed with it, so no other session can resume it afterwards.

A stopped turn leaves a session `open`.

A message to a subagent that already reported runs a turn there, but that
turn is not its delegated run:

- The subagent's `status` and run times stay as its run left them, the parent
  is not told a second time, and the turn takes no `max_children_per_session`
  slot.
- Stopping or killing the parent stops the turn, also when the subagent sits
  under a child of the parent that is itself idle. `subagents kill` on the
  subagent stops it and closes the session.
- The turn cannot be woken later, so `sessions_spawn` and `acp` spawns are
  refused in it. Do the work in that turn, or spawn from the sending session.

## Getting an Answer From Another Session

`sessions_send` asks, and the other session's answer comes back. The message
starts a turn there; that turn's final answer is the reply. The sending agent
does not have to be told to answer, and the answering agent does not send
anything itself.
The message is written to the other session's history as a message from the
sending session, at the point its turn starts, and the reply is the answer to
that very row: another sender's turn on the same session is never taken for it.

```text
sessions_send(session_key, message, wait_seconds=30, expect_reply=true)
```

| Result | Meaning |
| --- | --- |
| `replied` | The turn ended within `wait_seconds`. `reply` is its answer, `reply_status` how it ended (`succeeded`, `failed`, `cancelled`, ...). |
| `pending` | It has not ended yet. `task_id` names the request. |
| `queued` | `expect_reply=false`: the message is delivered and nothing comes back. |

> **Behaviour change.** Before replies existed, `sessions_send` only queued
> the message and returned `queued` at once. It now waits up to 30 seconds by
> default, and an answer that comes later starts a turn in the sending
> session. An agent that used `sessions_send` to notify another session
> therefore gets one more turn (and its tokens) per message. To keep the old
> behaviour, pass `expect_reply=false`: the message is delivered, the call
> returns `queued`, and nothing comes back.

A `pending` reply arrives on its own when the turn ends, as a message from that
session that starts a turn in the sender. The agent should end its turn rather
than poll. To wait longer in the same turn, `sessions_yield(task_id=...)`
returns the reply (`replied`), or `pending` again when `timeout_seconds` runs
out. A reply is delivered once: taken by `sessions_send` or `sessions_yield`,
it is not also sent as a message.

- **Every request is answered.** A turn that failed, was stopped, or was
  withdrawn from the queue answers with how it ended instead of text. A turn
  that said nothing answers that it said nothing. A reply longer than 16,000
  characters is cut (`truncated: true`); `sessions_history` has the rest.
- **The reply is the answer to that request.** It is the final answer of the
  turn the request itself started, whatever the session ran before or since:
  two sessions asking the same session each get their own answer. When that
  turn can no longer be found in the transcript (it was compacted away before
  the answer was read, which takes a restart in between), the reply says how
  the turn ended and to read `sessions_history`; another turn's text is never
  sent in its place. A turn that yields to subagents answers with what it
  said before yielding.
- **The reply survives a restart.** It is kept until delivered: after a
  gateway restart, a request whose turn was cut short is answered with that
  status, and a reply that could not be queued is retried.
- **A turn answering a request does not message the requester.** Its final
  answer is the reply, so `sessions_send` back to the session that asked is
  refused. It may message any other session.
- **No waiting in a circle.** When the target is itself waiting on the sender
  (directly or through other sessions), `sessions_send` returns `pending` at
  once instead of waiting.
- **Subagents and scheduled runs take the reply inside their run.** Nothing
  can be pushed to them after their turn ends, so a `pending` reply is theirs
  only through `sessions_yield(task_id=...)`; one still pending when the run
  ends is dropped.
- **The reply runs with the asker's authority.** The turn the reply starts has
  the tool access the asking turn had, not the answering session's. A reply
  to a console turn of yours is a turn of your chain, at that turn's
  permission mode, like the wake after a subagent it spawned (see
  [What a turn inherits](approvals-and-permissions.md#what-a-turn-inherits)).
  When the asking turn is no longer on record (its task row was pruned), the turn the
  reply starts can read and answer but runs no tools.
- **A reply to a chat.** When a person's turn in Telegram, Slack or another
  channel asked and ended before the answer came, the turn the reply starts
  posts its answer to that chat. Only a turn a person started counts: turns
  that other sessions started, and turns AgentOS started on the same session
  (a subagent's report, a scheduled run, a heartbeat), post nothing to a
  chat. If the gateway restarts between the reply and that turn's end, the
  answer stays in the session's transcript only.

Messages between sessions form an exchange: a message sent from a turn that
another session's message started belongs to the same exchange, one hop
deeper. So does a message sent from anything that turn caused: a subagent it
spawned, and the turn that wakes it when a subagent or background command
reports. Two limits in `[session_access]` stop agents that keep answering
each other:

```toml
[session_access]
max_exchange_hops = 8        # how deep one exchange may go (1-64)
max_exchange_messages = 32   # sessions_send calls in one exchange, in all (1-1000)
```

A send past either limit is refused with a message telling the agent to finish
with its answer. Replies do not count towards `max_exchange_messages`; the
limits apply to every caller, the console's agents included. A message you type
starts a new exchange.

## Steering and Stopping Another Session

A message waits its turn by default. An agent that started a session can also
reach the turn running there:

| `sessions_send(mode=...)` | What happens on a busy session |
|---|---|
| `followup` (default) | The message waits behind the running turn and what is already queued. |
| `steer` | The running turn reads the message at its next step (after a tool batch, or before it would end) and carries on with it. No reply comes back for it. If the turn ends before reading it, the message runs as the next turn. |
| `preempt` | The running turn is stopped and this message runs next. Messages other senders queued keep their place and run after it. |

`sessions_cancel(session_key)` stops the running turn and sends nothing.
`sessions_cancel(session_key, task_id)` takes back a message the caller itself
sent (the `task_id` its `sessions_send` returned) while it is still queued; a
request taken back gets no reply. The session stays open either way: to end a
subagent for good use `subagents kill`. `subagents steer` is
`sessions_send(mode="steer")` on a child, without waiting for a reply.
`sessions_cancel` also stops a turn still running on a session that has been
closed: closing ends what a session is sent, not the right to stop what it
runs.

On a session with no running turn every mode is a followup: the message
simply starts the next turn.

**Who may.** Three checks, on top of being allowed to send at all:

1. `[session_access] control` lets the sender drive that session:

   ```toml
   [session_access]
   control = "tree"          # tree (default) | pairs | none
   control_pairs = [["coordinator", "researcher"]]   # for control = "pairs"
   ```

   `tree`: the sessions the sender spawned, at any depth. `pairs`: those, and
   sessions of the agents `control_pairs` names (`[from, to]`, one way, `*`
   for any agent). `none`: no session drives another. A group chat, a
   scheduled run, a subagent or an API turn never drives a session outside
   its own tree, whatever the pairs say (one exception: a subagent spawned
   with `peers=true` is asked the pairs for the other members of its
   [spawn group](#subagents-that-talk-to-each-other)). The setting binds every agent, the
   one on your own console included: with `none` it does not steer or stop
   its subagents through these tools either, and it never drives a session
   it did not spawn unless a pair says so.
2. The running turn is not a person's. A turn somebody started (typed in the
   console or a paired browser, sent in a chat channel, fired by a schedule
   or a webhook, or sent over the API) is never steered or stopped by a
   session, whatever `control_pairs` lists and whichever session it runs on,
   a subagent's included. Only turns a session or the runtime started (a
   peer's message, a spawned task, a subagent's result, a wake) can be
   driven.
3. The sender has standing over the turn. For `preempt` and `sessions_cancel`:
   it spawned the session, or it runs under the same authority as the turn.
   For `steer` the running turn must also hold no more authority than the
   sender (tools, sandbox, approvals, working directory), because the turn
   acts on a steering message with its own authority; and the turn must be
   one that takes steering (an agent turn that has started; not a
   coding-harness turn).

A `steer` or `preempt` that fails a check is not refused: it is sent as a
followup, and the result says so:

```json
{"status": "queued", "task_id": "...", "mode": "followup",
 "requested_mode": "steer", "mode_reason": "authority_not_covered",
 "mode_note": "Sent as a followup instead of steer: the running turn may do more than this session, ..."}
```

`mode_reason` is one of `no_running_turn`, `control_not_allowed`,
`operator_turn` (the running turn is a person's), `no_steerable_turn`,
`authority_not_covered`, `no_standing`, `running_turn_changed`.
`sessions_cancel` has nothing to fall back to and is refused with the same
reason.

The checks are made against one turn, and only that turn is steered or
stopped. If it ends while the message is on its way and another turn has
taken its place, a `steer` or `preempt` is sent as a followup with
`running_turn_changed`, and `sessions_cancel` reports that nothing was
stopped; the turn that replaced it is never stopped on a decision made
about another.

`subagents kill` ends a session for good and is not governed by `control`:
an agent can always end what it spawned. It is refused, though, while the
turn running there is a person's (`Cannot kill ... now: ...`); try again
when that turn has ended, or let the person stop it. The `acp` tool's own
`cancel` and `close` are unchanged.

**What the target sees.** A steering message from another session is shown to
the running turn as a message from that session, not as something you typed,
and never widens what the turn may do. A stopped turn is recorded as
cancelled with source `preempt` and the session that stopped it.

**What a stop takes with it.** `preempt` and `sessions_cancel` also stop the
subagents and coding harnesses the stopped turn itself started (children of
earlier turns are left alone), and their held completion notices are dropped:
there is no turn left to answer them. This differs from the console's
`interrupt` (`sessions.send` with `queueMode: "interrupt"`), which clears the
whole queue, other senders' messages included, and lets the replaced turn's
children run on. `interrupt` is not offered to agents. When the stopped turn
was a subagent's spawned run, that run reports to its parent once, as
cancelled, like any other stop; a message that preempted it is answered to
its sender as usual. That report wakes the parent only when somebody else
stopped the run: a run its own parent preempted or cancelled is recorded as
cancelled (source `preempt_by_parent`) without starting a turn on the parent
to tell it what it just did. The children of a stopped turn are recorded
with source `parent_preempted` and shown as stopped by another session, not
by you. A turn that holds the session but has not started yet
(it is waiting for a run slot) is not cancelled by `preempt`: it steps aside
and runs after the preempting message.

Every message `sessions_send` delivers to an ACP coding session reaches the
harness inside a `<peer_message>` frame that names its sender, the follow-ups
of the session that spawned it included (their frame says
`relation="parent"`; nobody else's does), and is kept in the harness session's
transcript as that sender's message. The task given at spawn is the one
prompt the harness reads unframed. A parent's follow-up is still the harness
session's next task: its result is reported to the parent as before.

An ACP coding session keeps its own path: `sessions_send(mode="steer")` there
stops the harness's turn and sends the new text, `preempt` is refused, and
the `acp` tool's `cancel` stops it. A `steer` stops one turn: the one that was
running when the sender was checked. What is queued behind it stays and runs
after the new text, whoever queued it; if that turn has ended by the time the
message is queued, or nothing was running yet, nothing is stopped and the
message is sent as a followup (`mode_reason: "running_turn_changed"`). The
same rule about a person's turn holds: a `steer` that would stop a turn
somebody typed into the harness session is sent as a followup, with
`requested_mode` and `mode_reason` in the result.

The parent's own `steer` replaces its turn, so that turn's end is not
reported back to it: the replacement's is. When a session other than the
harness session's parent (one further up the chain) stops the parent's turn
this way, the parent is told: a completion with `status: "cancelled"`,
`stopped_by: "session"` and `stopped_by_session` naming who did it.

A turn that takes a message a person steered into it (typed into the session
while it ran) is that person's from then on: no session steers or stops it
afterwards, the session that started it included.

Ending a harness is not steering it. `subagents kill`, and the `acp` tool's
`cancel` and `close`, work on a harness the caller spawned whatever
`[session_access] control` says, `none` included. They are refused only while
a person's own turn is running there, until it ends.

The `acp` tool's `cancel` stops the turn that is running and nothing else:
what is queued behind it, a message a person sent included, keeps its place
and runs next. With no turn running it stops nothing (`cancelled: false`).
`subagents kill` and `close` end the session, so what was waiting there is
dropped with it; the result counts the messages a person sent among them in
`dropped_person_messages`, so the agent can tell the user. (`agentos acp
cancel` and the `acp.cancel` RPC speak for the operator and still clear the
session's queue.)

A turn that was steered answers in the exchange of the message it read: what
it sends on afterwards (`sessions_send` to another session) carries that
exchange's `conversation` and hop count, so the hop limit still bounds a
chain that passes through a steer.

## Subagents That Talk to Each Other

A subagent reaches its own session and the sessions it spawns, nothing else:
it cannot message its parent or the other subagents its parent started. An
agent that wants a team spawns each member with `peers=true`:

```text
sessions_spawn(task="research the topic", peers=true)
sessions_spawn(task="write the note from the research", peers=true)
```

The subagents one session spawned with `peers=true` form its spawn group.
Every `peers=true` child of the same parent session is in the one group,
whenever it was spawned: a member spawned later, for another piece of work,
joins the earlier ones and they see each other's task. A parent that wants
two separate teams spawns them from two sessions. A member can then:

- **message** another member or the parent with `sessions_send`; the reply
  comes back like any other (inline, or later as a message). A message waits
  behind the work the other session is doing, so it is answered after that;
- **list** them: its `sessions_list` adds each peer (`relation: "peer"`, with
  the first 400 characters of the task it was given) and the parent
  (`relation: "parent"`), key, agent and state only. These rows come on top
  of `limit`, which bounds the caller's own rows.

Nothing else opens. A member does not read a peer's transcript or its
parent's, and reaches nothing outside the group: not the parent's other
subagents, not what a peer spawned, not another parent's group. Each member
is told about its peers in its task.

Being a peer does not let a member drive another member's turn. Under the
default `control = "tree"` a `steer` or `preempt` to a peer is sent as a
followup (`control_not_allowed`) and `sessions_cancel` is refused: a
subagent does not drive a session it did not spawn. `control = "pairs"`
with a `control_pairs` entry naming the two agents lets a member steer a
peer (and stop a peer's turn that runs under the same authority as its own);
this is the one case where the pairs are asked for a subagent, and only for
the members of its own group. Nobody steers its parent.

The operator's settings still outrank the group. `visibility = "self"`
keeps every member to itself; `agent_to_agent = false` and `allow_pairs`
apply between members of different agents; the exchange limits
(`max_exchange_hops`, `max_exchange_messages`) bound a conversation between
peers like any other. `subagents.allow_agents` is asked of every member that
sends to a session of another agent, as for any other send: the parent's
right to hand work to that agent is not that agent's right to hand work
back. `peers=true` is for native subagents, not `runtime="acp"`.

Two waits are never entered in a circle. A member that asks a session which
is itself waiting on it (directly, through other members, or because that
session is the parent waiting inside its turn for the children it spawned)
gets `pending` at once and the answer later, instead of both waiting out the
timeout. And a subagent takes an answer only while its run lasts: when the
run ends, a request of its that still waits its turn on the other session is
taken back, so that session does not work on a question nobody will hear the
answer to (one whose turn already started finishes, and its answer is
dropped).

## Messages Across a Restart

A message one session sent another is not lost when the gateway restarts.

- **Still queued** (its turn had not started): it is queued again on the next
  boot with the same sender, kind and conversation. A reply the sender is owed
  comes from the turn that ran after the restart. When the target session was
  itself in the middle of a person's turn that the gateway resumes, the
  message waits for that resume, as it waited for the turn before.
- **Already running**: it is not run a second time, since it may have acted
  already. A sender that asked for a reply is told the turn was abandoned and
  can send again. Such a turn is never resumed as if a person had asked for
  it.
- **Not queued again**: a message to a session that was closed or deleted
  meanwhile; one queued more than 24 hours before the boot; a request whose
  answer nobody can take any more (the sender was waiting for it inside a
  run that ended with the restart, or the sender's session was closed); and a
  message to a session on a paired chat whose pairing was revoked meanwhile,
  or cannot be checked. A sender that asked for a reply and can still receive
  one is told it was abandoned.
- **Outcome unknown**: when the record of a request's turn is gone, the
  sender is told the outcome is unknown rather than left waiting.

A message is queued again once: a second restart before it runs carries the
replacing turn, not a second copy. When queueing it again fails, the message
stays as it was for the next boot, and its sender is not told it was
abandoned while it may still run: until then the sender hears nothing. The
gateway logs a `peer_requeue.failed` warning with the task and delivery ids.
The 24-hour limit above is the last stop: a boot after it tells the sender
the message was abandoned.

Replies are delivered only after the boot has finished looking for
interrupted turns. A reply that would wake a session whose own interrupted
turn is being resumed is held until that resume is over, so the wake does not
run in place of the turn it interrupted.

## Session Access

`[session_access]` decides which sessions an agent's session tools reach, and
which agents may spawn or message each other. One check covers
`sessions_send`, `sessions_cancel`, `sessions_list`, `sessions_history`, `sessions_yield` (with a
`session_key`), `session_pin`, `session_search`, the transcript hits of
`memory_search` (`source="sessions"` or `"all"`), the `acp` tool's per-session
actions and its `sessions` listing, and `cron` jobs bound to a named session
(`session_target = "session"`), and the `checkpoints.summary` / `checkpoints.diff`
reads an agent's own connection makes of the sessions it spawned
(`sessions.children` of the agent's own session is a read of its own session
and lists every run it spawned in every mode). An agent's own connection (its shell's CLI,
holding the token the gateway handed it) reaches only its own session and the ones it spawned
over RPC whatever `visibility` says, and those through this check; any other connection the
gateway recognises as an agent's reaches none; see
[Sessions an agent's connection reaches](http-api.md#sessions-an-agents-connection-reaches).
The defaults are fully open, which is how AgentOS
behaved before the section existed, and the section is not written to the
config file while it is at its defaults.

```toml
[session_access]
visibility = "tree"      # all (default) | agent | tree | self
agent_to_agent = true    # false: no cross-agent spawn, send or read
allow_pairs = [["coordinator", "researcher"], ["coordinator", "writer"]]
```

| `visibility` | An agent's session tools reach |
|---|---|
| `all` | Any session (subject to `agent_to_agent` and `allow_pairs`). |
| `agent` | Sessions of the caller's own agent, plus the sessions it spawned on other agents. |
| `tree` | The caller's session and every session it spawned, at any depth. |
| `self` | Only the caller's session. Completions are still pushed to the parent; `sessions_history(answer_offset=...)` may still page a cut-off answer of any session the caller spawned, at any depth; `subagents` still lists, steers and kills the caller's direct children, and `acp` still controls the harness sessions it spawned. |

- `allow_pairs` lists `[from, to]` agent pairs; `*` matches any agent. An empty
  list allows every pair. Pairs are directional: `["coordinator", "researcher"]`
  does not let `researcher` reach `coordinator`.
- Cross-agent `sessions_spawn` and `sessions_send` must pass both the pair
  policy and the caller's `subagents.allow_agents`. A spawn you start yourself skips
  only the pair policy: it still obeys `allow_agents` when that is set. A refusal names the setting
  that refused it, for example
  `session_access.allow_pairs does not list ['coordinator', 'writer']`.
- A session the caller spawned stays reachable under `all`, `agent` and `tree`,
  even on another agent and even with `agent_to_agent = false`, so a parent can
  always follow up with its own children.
- A hidden session answers exactly like a missing one: `Session not found`
  from `sessions_history`, `sessions_yield` and `acp`; `sessions_send` gives
  the same refusal for a missing key as for a hidden one; `sessions_list`,
  `session_search` and `session_pin` leave hidden sessions out (a pin target
  or prefix only matches visible sessions), and `memory_search` leaves out
  the transcript snippets of hidden sessions (curated memory and knowledge
  base hits are not a session's and stay).
- Your own CLI and web console are not limited by this section.
  Channel, cron, subagent and other agent callers are, and so is a turn one
  of them queued on a console session with `sessions_send`: the queued turn
  carries its sender's caller kind, and only a turn with no inherited
  authority, or with one captured from a CLI or web caller, counts as
  yours. The same holds for the turns that follow from one: a subagent
  or background-command completion wakes the parent session, and a `/goal`
  continuation turn runs, under the ceiling of the turn that spawned the
  child, started the command or set (or last refined) the goal. The ceiling
  is kept with the task record and the goal, so it survives a gateway
  restart; a wake for a child one of your own turns spawned stays yours, and
  so do a reply to a request your console turn sent and the next turn of a
  goal that follows a console turn of yours.
  Text queued in `collect` mode with a different ceiling is never merged into
  a pending turn. A wake or continuation turn never starts from more than the
  turn behind it, and one whose origin carried no ceiling carries none.
  A turn an inbound hook starts (`/api/v1/hooks/agent`) counts as yours
  under `[session_access]`: it runs as a web turn with no ceiling, on the
  strength of the hooks token you issued.
- Contexts that may not read private memory (group chats, cron, subagents)
  were already confined to their own session and its children; `self` narrows
  them further.
- The `subagents` tool reaches the caller's direct children in every mode. A
  turn you started yourself, and a subagent in a chain you started, also reach
  the sessions those children started, except under `self`.
- Not covered: `cron list/get/runs` show the
  agent's jobs, which belong to the agent rather than a session (a job
  already bound to a session the caller cannot reach can still not be
  updated, toggled, run or removed). They do not reach another agent. A cron job
  stored before a policy was set keeps its binding and runs as scheduled;
  the policy gates changing it. `cron` script and elevation grants still go by
  the envelope's caller kind, as before this section existed.

The order of these checks is drawn in
[`architecture.md#session-access-decision`](architecture.md#session-access-decision).

An agent cannot change this section through the config RPCs; set it with
`agentos config set session_access.visibility tree --config <path>` or by
editing the file, then restart the gateway. `agentos doctor` reports agent ids in `allow_pairs` that
match no configured agent (`session_access.unknown_agent_in_pairs`).

## Export a Transcript

Export Markdown:

```sh
agentos sessions export <session-key>
agentos sessions export <session-key> --output session.md
```

Export JSON:

```sh
agentos sessions export <session-key> --format json --output session.json
```

Exported transcripts are useful for bug reports, audits, or moving a task into a
document. Transcripts export messages from the gateway's active chat history
window (up to the 200-message gateway limit). Remove secrets, private local paths,
provider tokens, and private channel identifiers before sharing an export publicly.

## Delete a Session

```sh
agentos sessions delete <session-key>
agentos sessions delete <session-key> --yes
```

Deleting a session is for cleanup. Export first if you may need the transcript
later.

The files you attached are kept under `<media>/transcripts/<session id>/` and
are deleted with the session, also when it is pruned or reaped. They stay when
something may still need them: a session forked from it or spawned by it
remains, or another conversation names the directory. Also kept are files from
before a reset (the archive the reset writes refers to them) and files from
channel messages and `agentos agent`, whose directory several sessions can
share. A file that cannot be deleted is logged and does not stop the removal.

## ACP Harness Sessions

When the agent delegates to an external coding harness with
`sessions_spawn(runtime="acp", acp_agent="claude", ...)`, the child is a
regular session whose key looks like `agent:main:acp:1a2b3c4d`. It shows up
in `agentos sessions list`, keeps its own transcript and token/cost totals,
and its final answer is pushed back to the parent with a `Stats:` line.
`oneshot` children close after one turn; `persistent` ones accept
`sessions_send` follow-ups (`steer` cancels the running turn first).
`agentos acp sessions` lists the harness side (process, resume record),
`agentos acp cancel <key>` stops a running turn and `agentos acp close
<key>` ends the harness. See [`acp-agents.md`](acp-agents.md).

## Web UI Workflow

The Web UI uses the same session system. In the control console, the
**Sessions** list beside the menu lists, searches and opens sessions (by name as
well as by key); a row's `⋯` menu (or right-click) has Open in new tab,
Rename, Pin, Reset, Export, Copy session key and Delete. The
**Sessions** page (`/control/sessions`) does the same in bulk; click a row's
name to rename it inline — Enter saves, Escape cancels, and an empty value
clears the custom name. In Chat, the header `⋯` menu has Rename, Compact,
Reset session, Export and Copy session key; the header shows the name once
set. See [Web UI](web-ui.md).

Open:

```text
http://127.0.0.1:18791/control/
```

## Troubleshooting

If commands cannot reach the gateway:

```sh
agentos gateway status
agentos doctor
```

If old context appears summarized, the session may have compacted older
history. This is normal for long sessions under context pressure. Export the
session when exact text matters.

Read next:

- [`architecture.md`](architecture.md)
- [`features/compaction-and-cache.md`](features/compaction-and-cache.md)
- [`web-ui.md`](web-ui.md)
- [`operations.md`](operations.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
