# Changelog

All notable changes to AgentOS will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [Unreleased]

### Fixed
- **The first wallets of a vault, made in bulk, keep their recovery phrases.** In the
  macOS app's full desk and on the web console's Trading page, the page that hands out
  the keys and phrases of a batch went away as soon as the new wallets were on the list,
  or never came. The keys stayed in the vault; the phrases, which only that page could
  still ask for, were lost. That page now stays until you close it, also in a narrowed window, when the
  gateway or the connection is away for a moment, or when another view was chosen; and
  a second click or a held key that was meant for the form before it does not close it.
  The same holds for the answer of an import in bulk that says which keys failed.
  On the web console, shown keys still leave the screen after two minutes or in another
  tab; for a batch, the vault password now shows them again, for as long as the gateway
  holds them.

- **macOS app: what is typed into a wallet sheet no longer lands in the chat behind it.**
  When the chat was drawn anew while the sheet stood, for instance because the gateway was
  away for a moment, the chat took the focus: the rest of the vault password went into the
  message box, and Return sent it to the agent. Nothing behind a wallet sheet can have the
  focus now, and the page with the download begins in its password field.
- **macOS app: no key or password stays in a wallet sheet over a locked vault.** An exported
  key, keys typed for an import and typed passwords are emptied once the vault is known to
  be locked.
- **macOS app: what is typed on for a wallet sheet that has gone goes nowhere.** A sheet
  that is waiting for a password or a key goes by itself when the gateway is away for a
  moment or another chat is opened. The chat took the focus then as well, and Return sent
  the rest to the agent. What is typed on goes nowhere now, and the chat does not take the
  focus by itself, until you click, use a shortcut of the app or another window, or have
  typed nothing for ten seconds. With the keyboard alone: press Tab to where you want to go
  on and wait a second, then type, or press Return or Space; a paste there needs a letter
  or a click first. A button of a request that comes up meanwhile can be pressed after a
  second too.
- **macOS app: the chat no longer takes the focus from where you type.** The message box
  took it whenever the chat was drawn anew, for instance when the gateway was away for a
  moment: what you were typing in set-up, Settings, Jobs, Skills, the inbox, the
  files or browser panel, the search for a session, an agent or a model, a session's name or
  the reason for an approval went on into a message, and Return sent it to the agent. By
  itself the box now takes the focus only when nobody is typing in another place, and not
  while a word is unfinished there or a field was taken from under your caret: until Return,
  Escape, Tab, a click, a shortcut or ten seconds without a key. Text from voice input that
  comes late is put into the box without taking the focus from you.
- **macOS app: the chat has the focus once a dialog closes** that was opened while nothing
  had it, for instance Settings opened while the gateway was away.

## [2027.1.2] - 2027-01-02

### Added
- **API keys for the OpenAI-compatible API.** A client no longer has to hold the
  gateway token, which controls the whole gateway. `agentos gateway api-key <name>`
  prints a key once, with the `[[gateway.http.api_keys]]` entry for your config;
  `agentos config reload` applies it. A key opens only `GET /v1/models` and
  `POST /v1/chat/completions`, in token mode. An entry can limit it to named agents
  (`agents`), to a number of requests per minute (`rate_limit_per_minute`) and to
  sessions it began itself (`own_sessions`). See
  [`docs/http-api.md`](docs/http-api.md). (#4759, #4762, #4805, #4814)
- **macOS app: MCP servers in Settings.** **Settings › MCP** shows each server with its
  state, sign-in and tools. You can add, edit, switch on and off, remove, connect and
  sign in to a server there, and set its tool filter, environment, folder and timeout.
  Changes to the settings wait for **Save**.
  (#4792, #4810, #4817, #4818, #4833, #4834)
- **macOS app: the default permission mode in Settings.** **Settings › Approvals** sets
  Ask, Auto or Bypass permissions, and asks first before it makes Bypass permissions
  the default. It applies after a restart of the gateway. (#4809)
- **macOS app: Subagents at once.** The form of an agent has this limit now, as the web
  console does. (#4784)
- **Web console: why an MCP server is down.** Settings › MCP says **Reconnecting**, with
  the last error, the failed attempts and the time of the next one. (#4807)
- **Channels say at once that a connection is lost or back.** This holds for Slack in
  Socket Mode, Discord and email. A Telegram channel whose polling has failed for 30
  seconds reads `disconnected`; before, it said `connected`. (#4748, #4791)

### Changed
- **Web console: the pages are in the menu, and phones have a bar at the bottom.**
  The rail at the left edge is now a rounded menu with an item for each page, with
  Search, Settings and the status menu at its foot, and marks the page you are on. The
  AgentOS mark is still at its top, and on a phone beside the title of **More**. The
  filter by agent, which was an initial at the top of that rail, is a button beside
  **Filter sessions** now: it names an agent only while it filters by one, and ending
  the filter also takes that agent from **New session**. The
  **Pages** pane is gone; **View all** at the head of the Sessions list opens the
  Sessions page. In that list a title has the whole first line, with the time below
  it. Below 768 px a flat bar at the bottom (Sessions, Home, New session, Inbox,
  More) replaces the bar at the top and its menu button, and steps aside while the
  on-screen keyboard is open. At exactly 768 px the console now has the wide layout.
  Routes and keyboard shortcuts are the same. The macOS app does not change. See
  [`docs/web-ui.md`](docs/web-ui.md#layout-and-routes).
- **Web console: one flat button style, and requests on the composer's panel.**
  Buttons on every page are pills, or circles for a lone icon, without gradient,
  shadow or outline. A request that waits for you is now the upper part of the
  composer's panel and begins with a sentence that says who wants what, such as
  "builder wants to run a command". The approval tray, the Inbox and trades show it
  the same way. On a phone and in the tray the answers stand two by two, with **Deny**
  first. Below the command stand the folder it runs in and its variables, one in a
  line; a value that looks like a secret shows its length, and **Show** beside it.
  **Open session** is offered only for a request of another session. What each answer
  does has not changed; for half a second after an answer has moved, or after any
  other press, it takes no press, so a double click cannot approve what slid under it,
  and does not leave the focus there for the next Enter. While an agent has nothing to
  show yet, the chat says **Working on it** beside eight dots with a light that runs
  round them.
  The macOS app does not change. See
  [`docs/web-ui.md`](docs/web-ui.md#approvals).

- **Web console: it shows where things come from and where they go.** The mark of the
  current page glides from item to item of the menu, and the phone's bar has such a mark
  now too. Tabs, switches with several choices, the menu of Settings and the command
  palette have the same mark; in the palette it keeps up with an arrow key that is held
  down. In the Sessions list a session that goes closes its gap, a new one makes its
  room, and when one moves up the others make room before it fades in. A page and a
  conversation fade in, and so do the pages that **Sessions** and **More** open on a phone.
  A request, and what holds it, only fades: its answers never move by an animation.
  In a chat your message rises from the field, what the agent sends gets clearer in its
  place, and **Worked for**, a tool's details and **Thinking** open and close with the line
  you pressed staying where it is. The queue, the side panel with its rows, the commands and
  **Stop** come and go softly too, and while a request waits in the chat all of these do so
  at once.
  The first message of a new session is in the chat from its first moment.
  Dialogs and menus open without a bounce. With the system's "reduce motion" everything
  is there at once. The macOS app does not change.
- **Web console: the other lists show what goes and what comes, too.** Scheduled jobs, the
  Task Manager and the lists of Settings (agents, channels, MCP servers, skills, memory,
  environment, learned habits, devices) close the gap of what is removed and make room for
  what is new. On the Sessions page a row fades before its gap closes. A filter and a sort
  show their result at once. When a page opens, its parts come in together with it instead
  of one after the other. A dialog that asks about something names it until it is gone.
  The macOS app does not change.
- **Web console: what you open on a page opens and closes softly, as in a chat.** The output
  of a scheduled run, the models of a session in Usage, a GitHub ticket, the value of a
  variable, the hidden tokens of Trading and the folded parts of Settings make their room
  and give it back, and what they load once they are open makes its room too. Where only one
  is open at a time, the row you press stays under your finger while the one above it closes,
  as far as the page can scroll and until you scroll yourself. Beside an
  approval, or someone who waits to be let in, they open at once. In a browser that cannot
  show what a closed part held, the folded parts of Settings close at once. The macOS app
  does not change.
- **Web console: fields and boxes are flat, like the menu and the buttons.** A field is a
  rounded ground a step stronger than a button, without an outline, and so is a select; what
  you cannot change has a dashed edge instead of a ground. A box on every page has the
  ground of the Sessions list and a large corner, without an outline or a shadow, and
  nothing lifts under the pointer. What lies inside a box, such as a log, a command or a
  list, is a soft ground and not a second frame. The current item of the Settings menu
  looks like the one of the Sessions list, and neither it nor an open request in the Inbox
  has a bar at its edge. With the system's "increase contrast" a field has its
  outline again. What each control does, its text and its size have not changed. The
  macOS app does not change.
- **Web console: the chat and its side panel are flat, too.** Cards, live and opened
  work, code, attachments and the side panel have a ground and no outline or shadow;
  your own message has a flat tint, and a table or a quotation in a reply only its
  lines. In the dark theme a request or a question stands out from the cards around it
  by its ground. In the light theme what lies inside a box has a warmer ground, on every
  page. With "increase contrast" the composer has an outline. What each control does,
  the text and the size of the controls have not changed. The macOS app does not
  change. See [`docs/web-ui.md`](docs/web-ui.md).
- **Web console: your MCP servers come first.** In Settings › MCP the servers and **Add
  server** stand right under the main switch. The Robinhood card is gone: it is one of
  the presets in **Add server**. (#4787)
- **A gateway command goes by the gateway that runs.** `agentos upgrade`, `restart`,
  `stop` and `status` find it on the host it was started on, and `upgrade` also on its
  port. After a change of `host` in the config, use `stop` and `start` to move it.
  `upgrade` exits with 1 when a gateway does not answer after the install or runs with
  another `--config`, and says what to run. (#4746, #4778, #4796)
- **Saving settings no longer writes every default into `config.toml`.** A default that
  you never wrote stays out of the file. A file that already holds them is not cleaned
  up. (#4821)
- **Scripts: some commands have other exit codes.** `agentos sessions resume`, `delete`
  and `export` exit with 1 or 2 when they fail, and no longer with 0. Most commands exit
  with 2 when the config does not load, with one line in place of a traceback that could
  show a token. `agentos cost --by-model` is grouped by model with `--csv` and `--export`
  too. (#4857, #4895, #4896)
- **A tool result of an MCP server no longer holds base64 data.** For an image, audio or
  other binary data the model gets one line that says what it was. One screenshot could
  fill most of the room for tool results. (#4921)
- **`/reset` and deleting a session.** The usage shown for a session starts at zero after
  `/reset`; its spending limit still counts what was spent. Deleting a session also
  deletes the messages from before a reset, and the files attached to the chat unless
  something else may still need them. (#4750, #4892, #4893)

### Removed
- **The pools.fun token launcher is no longer bundled.** It was outdated. A copy that you
  installed yourself no longer gets `POOLSFUN_PRIVATE_KEY`, and an agent cannot broadcast
  with it. (#4777)

### Security
- **The file tools use the file that was checked.** When a folder on the path is replaced
  by a link between the check and the use, reading, writing, editing, patching, publishing
  and deleting are refused. This covers the file, media, memory and skill tools,
  screenshots and the files a reply attaches. `grep_search` still opens files by path, and
  on Windows a folder that is swapped more than once in that moment is not noticed.
  (#4752, #4789, #4798, #4801, #4823, #4825, #4831, #4837, #4841, #4850)
- **`publish_artifact` follows the rules for protected files.** Publishing a workspace
  `.env`, for example, is refused. (#4812)
- **Auto asks about more spellings of destructive commands**, such as
  `git clean --force`, `git push --mirror`, `git update-ref -d`, `grm` and a delete behind
  `caffeinate`. See
  [`docs/approvals-and-permissions.md`](docs/approvals-and-permissions.md). (#4804)
- **Turns from the OpenAI-compatible API are held closer.** They can no longer create,
  edit, delete or install skills. What their shell starts through the `agentos` CLI keeps
  their limits and cannot schedule jobs, and so does work handed to a subagent.
  (#4756, #4758, #4760)
- **A signed trading request with a field that nothing reads is refused.** The approval
  sheet showed such a field as if it were a term. (#4754)
- **Keys stay out of more messages.** Errors of MCP servers show only the host of a URL and
  mask configured headers and variables. The `robinhood-chain-stocks` skill names an RPC
  provider by its host. (#4765, #4807, #4832, #4844)
- **No hook runs while the branch of a managed worktree is made or deleted**, also one that
  a coding harness added to the git config just before. (#4751)
- **The saved sign-in of an MCP server is deleted with it**, and also when the server is
  renamed or gets another URL. You sign in again then. (#4806)

### Fixed
- **Usage history: two rare ways to lose or hold up rows are closed.** The first model call
  written to a new `usage.db` was lost when something else was writing to that file at that
  moment; it waits up to 5 seconds now, as every later one does. And when a log line
  of the thread that writes the history failed, for example because the log's output had
  been closed, the thread could end and no call was recorded any more until a restart. Now
  it goes on with the rows that wait.
- **Web console: the sheet that asks for your passkey can be used by key.** It takes the
  focus when it opens, and no button in it does, so an Enter that was on its way neither
  signs nor cancels. Tab stays in the sheet. What gets signed can be reached with Tab and
  read to its end with Page Down or the arrow keys when it is longer than its place. When
  the sheet closes, the focus goes back to where it was. **Cancel** pressed twice, or
  held, does not start the same change again.
- **Web console: a double press on Approve no longer lets in the next person too.** When
  two people waited to be let in to a channel, the second came to the place of the first
  as soon as that one was answered, and the second press of a double click approved them.
  In the Inbox and in Settings › Channels these answers now take a press only when it was
  meant for them, as the answers to other requests do; the same holds for **Deny** in
  Settings › Channels. In Settings › Skills, a double click on **Install** no longer goes
  on to **Install anyway** when the security scan has blocked the skill.
- **macOS app: a send or a burn is asked about and not skipped.** **Send now** and **Burn
  now** ask once more in the same place, and a key that was held, or pressed twice,
  answered that question too, so what cannot be taken back was sent at once. Now the
  second press counts only half a second after the first, and a held key never does. The
  question also belongs to what is on the screen: when the wallet, the recipient, the
  token, the chain or the amount changes, it is asked again.
- **macOS app: more buttons are not answered by a double click.** **Fire now** and **Sell
  now** of a price trigger or a bracket ask once more in the same place, and a double
  click went through the question. A double click on **Pause** could resume at once, and
  one on **Unwrap** unwrapped twice. A press on these now counts only half a second after
  the one before and after the button has come to its place. The same holds for
  **Install via …** of something a skill is missing, in the web console too: the next one
  on the list could be installed as well.
- **macOS app: a coding agent's question is not answered by a stray Enter.** An Enter
  that was on its way when the question came sent an empty answer. When a question was
  answered elsewhere, its field stayed for the next one, and one Enter answered that.
  Now each question has fields of its own, and an Enter is not taken in the first half
  second after its field came. After that, Enter sends what you have typed at once. When
  you have typed nothing, the first Enter is not taken and a second one sends.
- **macOS app: a swap or a bridge is confirmed only at a price you could read.** When the
  price in the sheet was too old, its button fetched a new one and confirmed it with the
  next press, so ⌘↵ pressed twice accepted a price nobody had seen. Now nothing can be
  confirmed while a new price is on its way, and a press counts only half a second after
  it is there. The word you type for a large amount has to be typed again when the new
  price is worse. The sheet also closes when the primary wallet is changed elsewhere,
  and no longer goes on for the new one. Once sent, it stays until the answer is there:
  such a change could take it away before, and the app then never said whether the swap
  or the bridge had gone through. Escape also closes a sheet of the trading page when
  nothing in it has the focus.
- **macOS app: a wallet sheet stays open while it works.** The X or a click beside the
  sheet could close it while new wallets were being made, and with it went the only
  download of their recovery phrases. The same holds for the other wallet sheets, such as
  the import of many keys, which says at the end which of them did not go in.
- **macOS app: a bridge is held to the price you confirmed.** The app did not tell the
  gateway which amount was on screen, so a bridge could go out at a worse price than the
  one in the sheet. Now it sends the expected and the least amount along, as the web
  console does and as a swap does. When the bridge can no longer keep to them, nothing is
  sent, and the sheet shows the new price. When the price falls only while the gateway is
  about to send, nothing is sent either, and the bridge is listed as failed.
- **macOS app: a double click on Buy now of a recurring buy buys once.** The button was
  enabled again as soon as the first answer was there, so when that came quickly the second
  click bought once more. This was so at the trading desk, above the composer and under
  Automations, and on the card of a recurring buy in the chat. Now a second click counts
  only half a second after the one before and after the button is enabled again.
- **macOS app: a double press no longer grants the next request too.** When several
  requests waited, the next one came to the place of the one just answered, and the
  second press of a double click granted it. **Allow Once**, **Always Allow** and
  **Switch to Auto**, **Approve** in the attention panel, on a setup request and on an
  order, a recurring buy, a price trigger or a bracket, and **Pair** and **Deny** for
  someone who waits in Settings › Channels now take a press only half a second after the
  press before, and after the request has come to its place, however long the answer to
  the one before took. ⌘↵ on an order, a recurring buy, a price trigger or a bracket
  follows the same rule, also right after a click, and so does the second press that
  confirms an order of high value. A double click on **Install** no longer goes on to
  install a skill that the security scan has blocked. Return still denies at once when
  the approval dialog opens, and now also when the request shown is answered elsewhere with
  the focus on one of its answers: the focus goes to **Deny**, or **Decline**, of the next.
- **Approval prompts: an agent's text can no longer pass for AgentOS's own.** In a chat, a
  command with a backtick could end the code it was shown in, and on Telegram a second line
  was enough: the rest could read as an approval, a link or, on Slack, a mention. The command
  and the tool's name now stay in their code marks on Telegram, Slack, Discord and Teams, and
  control and format characters, odd spaces and characters that are blank by definition are
  written as codes. A command too long for one message
  comes in up to eight numbered parts with the buttons under the last one: before, Telegram
  had them under the first, and on Slack the block with the buttons was over the length Slack
  takes. A longer one can only be denied in the chat; approve it in the console or the
  desktop app. In every client, the warnings on a signing command, on input to a background
  process and on a repository's setup command now state what happens, or the commit, first;
  the recipient, mandate, process command, base ref and directory follow in quotes. What an
  approval covers has not changed. See
  [`docs/cli.md`](docs/cli.md#platform-native-interactive-approvals).
- **Web console: a very long warning no longer keeps the page still.** A patch names
  its files in the warning of its approval, and one file name of 100,000 Arabic letters
  stopped every page for many seconds before the request could be denied. The whole
  warning is still there, and it is drawn in less than a second.
- **Image Flows: an approval starts with the real price.** When an agent's run needs your
  approval, the prompt showed the flow's name and the values the agent changed before the
  price, so an agent could write a lower price there and you read that one first. The
  price and the limit, and your earlier "no" if there was one, now come before the name
  and the values, which are quoted and shortened. The line `flow_run` in the prompt has
  the price and the limit too, so a prompt in a chat channel, which showed only the name,
  now says what the run costs. `flow_run` also refuses an override that is longer than 100
  characters or has a line break or a hidden character in it. What an approval covers and
  the amount the run is capped at have not changed. See [`docs/flows.md`](docs/flows.md#agent-tools).
- **Web console: "Unlock approvals" is now "Unlock this browser", and no longer lies
  across the page.** The form was a bar above every page, over the Settings menu too,
  whenever a page or a setup request needed it. It is now one dialog that opens from
  where you need it: **Unlock** in Settings › Agents and Settings › Approvals, on a setup
  request and beside **Undo**, **Unlock this browser** in GitHub. The old name was
  misleading: your answer to an agent's command approval needs no unlock. The dialog
  closes by itself once the browser is unlocked. An unlock link that was used or has
  expired opens it on the page the link leads to. See
  [`docs/web-ui.md`](docs/web-ui.md#setup-requests).
- **Web console: pasting the owner secret unlocks a browser once, as documented.** The
  console kept the secret for the tab and never traded it, so the next tab was locked
  again. It now trades it for the remembered proof that an unlock link gives, and drops it.
- **Web console: an open tab stays unlocked when the gateway restarts.** It connected
  again with what it had when it was loaded, so a tab that was unlocked since then, by a
  link or a secret, was locked. It now presents what the browser holds at that moment.
- **Trading: bridges through Across work again.** Across replaced the contract that
  takes its deposits, and the AgentOS DEX now names it by a new id. The engine still
  expected the old one, so a bridge that Across served was refused before anything was
  signed. No funds moved. Bridges through Relay were not affected.
- **macOS app: a good engine no longer reads as one that does not start.** The app
  judged a command it had run as soon as the command ended, now and then before it
  had read what the command printed. It could then offer to install a working
  engine again, or call a finished step of the installer or a finished engine
  update failed. It now reads the output to its end first, and waits at most half
  a second longer when a process left in the background keeps the output open.
- **Local model servers work without an API key.** With vLLM, LM Studio or OVMS and no
  key set, AgentOS sent an empty `Authorization` header that its own HTTP client
  refuses. No request reached the server, and the chat retried for about a minute
  before failing with `Illegal header value`. The header is now left out when there
  is no key.
- **Checkpoints: a restore keeps the files the checkpoint left out.** A file that was
  ignored when the checkpoint was taken, such as a `.env`, could be deleted by a restore
  after `.gitignore` had changed. The same holds for files over the size limit, with new
  checkpoints. A new repository inside the workspace no longer stops checkpoints.
  (#4920, #4926)
- **macOS app: "12,5" in the recurring-buy form is 12.5, not 125.** Text that can be read
  in more than one way, such as "1.234,50", is refused. (#4917)
- **macOS app: small fixes.** With a Japanese, Chinese or Korean input method, Enter
  accepts the word and no longer sends the answer. Each of several dropped images that
  carry a flow is asked about. The app includes its license notices. (#4803, #4899, #4900)
- **Scheduled jobs.** (#4851, #4852, #4853, #4856, #4901, #4918, #4924)
  - A job that errors had stopped runs again when you turn it on.
  - **Run now** keeps the own time of a one-shot job.
  - Editing a job no longer moves its reminder to another chat, or changes its session,
    its arguments or its failure alert.
  - Sunday written as `7`, and steps such as `5/15`, are read as the scheduler reads them.
    In the macOS app, editing such a Sunday job could make it a daily one.
  - In the macOS app an interval is saved as shown, and **Duplicate** copies the schedule
    and the delivery.
  - The `cron-watchers` scripts no longer report a list of over 500 items again and again.
- **Channels.** (#4799, #4800, #4845, #4846, #4854, #4855, #4903)
  - Slack: files are uploaded again, and `&`, `<` and `>` reach the agent as typed.
  - Telegram: a reply in a group without topics is no longer refused, a reply whose
    formatting Telegram refuses is sent as plain text, and files go to the topic of the
    chat. In Slack they go to its thread.
  - Telegram and Discord stop with the reason when the token is refused, and wait longer
    after each failure.
  - Email with `mark_seen = false`: new mail is answered also with many unread mails in
    the folder. Older unread mail counts as handled at the first poll.
- **Subagents answer in the chat that began the work.** In a session that several chats
  share, an answer or a notice could go to the chat that spoke last. A notice also
  survives a restart, and an answer no longer follows the notice that none is coming.
  (#4763, #4764, #4820, #4829, #4836, #4843)
- **Coding harnesses.** When a session is removed before its turn starts, the task no
  longer runs on the agent's own model. Two gateways that share a media folder no longer
  delete each other's images. (#4824, #4839, #4847, #4894)
- **Memory.** Search finds a Chinese word inside a longer one, no longer finds notes that
  were deleted while the gateway was stopped, and reads a note again that was replaced by
  an older file. Session hits that cannot be read no longer take the place of others.
  What a turn without memory capture starts has none either.
  (#4708, #4757, #4790, #4815, #4890, #4891)
- **Usage: lost calls are no longer shown as $0.** A day whose calls could not be recorded
  reads "Not recorded", and figures that miss some calls read "at least", in the console
  and in `agentos cost`. (#4755, #4793, #4797, #4816)
- **Models.** An error that OpenAI or Anthropic reports inside a stream is tried again, and
  then the fallback model is used. (#4925)
- **Tools.** `web_fetch` returns the links of a page that has no article. `web_search` says
  when DuckDuckGo refused the search. `read_spreadsheet` shows Excel dates as dates.
  `edit_file`, `apply_patch` and `memory_save` name a file that is not UTF-8. On a Mac with
  Apple's git, the git tools work in confined turns. `skill_edit` keeps the description of
  a skill saved with a byte-order mark. The `wallet-trading` skill names only options that
  exist. (#4828, #4830, #4838, #4842, #4848, #4849, #4889, #4902, #4919)
- **MCP servers.** Editing one in the web console keeps the fields the form does not show
  and arguments with spaces. A sign-in that is refused ends at once, and one that is never
  finished after 10 minutes. A masked secret is matched to its entry by name and content;
  when it cannot be, you are asked to enter it again. (#4786, #4808, #4813)
- **Gateway.** `agentos gateway start` ends at once when the gateway has exited, with the
  reason. A gateway whose start fails exits and does not stay without serving. A start
  no longer looks up the host of `x_search`, and one database file that cannot be opened
  no longer changes how all are read. (#4747, #4781, #4782, #4826)
- **Moving from Hermes.** `agentos migrate hermes` imports the MCP servers, and the skills
  that sit in category folders. Run it again if you migrated before. (#4922, #4923)
- **Web console: small fixes.** The GitHub page waits for its tickets before it says there
  are none, the agent switcher opens again without an old spinner, and screen readers get
  better headings in Settings. (#4753, #4788, #4827)

## [2026.12.31] - 2026-12-31

### Added
- **Ask for a change of the code on GitHub.** Somebody on a list of yours writes
  `@your-agent change: …` in an issue. The agent writes the change in a copy of the
  repository, your own check runs on it, closed off from the machine and the network,
  and you read the lines, the result of the check and every text in the web console
  or the macOS app. Only what you approve is pushed, to the agent's own fork, as a
  draft pull request. Ask for changes, or discard it. It is off by default and
  switched on in `[work.change]`. Only a gateway on Linux writes and checks changes.
  When your setup keeps requests waiting, such as a missing `check_command`, the
  GitHub page, Home, the Inbox and the app's **Needs you** say so once, with why, and
  the app sends one notification. It was tested with a simulated GitHub: begin with a
  repository of your own that you can afford to lose. A table with `enabled = true`
  that is in your config already, where it had no effect in 2026.12.30, takes effect
  now. See [`docs/github-work.md`](docs/github-work.md#changing-code).
- **`cron-watchers`: be told when a number gets too low.** The new
  `watch_threshold.py` reads one number from a JSON response and reports once
  when it drops below a threshold and once when it is back, with an optional
  scale for integer base units and an optional maximum age. A missing, stale or
  invalid number fails the run and keeps the last good state. `agentos skills
  view cron-watchers` has the arguments.
- **The gateway says when a messaging channel changes state.** A new
  `channel.status` event (`{name, state}`) goes to Control connections when a
  channel starts, stops, fails, retries or recovers, so Settings › Channels in
  the web console and the desktop app updates without waiting for its next
  poll. Both already listened for the event; nothing sent it. See
  [`docs/http-api.md`](docs/http-api.md).
- **A failed integrity check shows among the things that need you.** The gateway
  refuses an order, a DCA plan, a price trigger or a list of paired devices that
  was changed outside it, but neither app said so. The web console's Inbox and Home
  and the desktop app's **Needs you** now list it with what to do. An order, plan or
  trigger stays there until you dismiss it, the paired devices until their list is
  verified again. An alert sent while no app is connected is still missed, except
  for the paired devices. See [`docs/web-ui.md`](docs/web-ui.md#attention-inbox).
- **Choose how long the usage history is kept.** `[usage] retention_days` deletes
  the records of single calls that are older, for good. The default `0` keeps all
  of them, as before. Budgets and the totals of a session do not change. Only you
  can set it, and it needs a restart. See
  [`docs/usage-and-cost.md`](docs/usage-and-cost.md#usage-per-day).

### Changed
- **The OpenAI-compatible API takes 4 MiB per request by default, not 20.** A
  larger one is a `413` that names the setting, `[gateway.http] max_body_bytes`.
  Raise it if a client of yours sends more. A value in your config stays as it is.
- **Session names on the OpenAI-compatible API are plain.** The `<name>` in
  `X-AgentOS-Session-Key: agent:<agent_id>:openai-<name>` may hold only ASCII
  letters, digits, `.`, `_` and `-`. Another one, such as `a:b`, is now a `400`, and
  the client has to pick a new name; the old session stays in the console. The key
  the API makes for a `user` can still be sent back. See
  [`docs/http-api.md`](docs/http-api.md).
- **Trading: a signed request to fire a bracket names its leg.** Without one the
  gateway took the leg nearest to the price at that moment, which was not in what
  you signed. It now refuses that. The chat card sends the leg it shows; when it
  knows no price, fire the bracket from the Trading page of a paired browser. A
  signed deposit into a position that exists may leave out the wallet, as the
  position's owner pays. See [`docs/remote-access.md`](docs/remote-access.md).

### Security
- **A hard link to a protected file counts as that file.** Under another name it
  got past the check of the path. The file tools, `apply_patch`, the media tools and
  the files attached to a coding harness now refuse a link to AgentOS's own files in
  every mode, and treat one to `~/.ssh` or a cloud credential folder like the file
  itself. A link to a `.env` somewhere else is not noticed, and `exec_command` does
  not look for links. See
  [`docs/approvals-and-permissions.md`](docs/approvals-and-permissions.md).
- **Auto asks about more commands that do not show what they run.** Some that ran
  unasked now ask. See
  [`docs/approvals-and-permissions.md`](docs/approvals-and-permissions.md).
  - Input to a running process with a control character in it, such as Ctrl-U or a
    carriage return within a line. A Ctrl-C alone does not ask by itself.
  - Input to an interactive bash is read with `#` as a comment and as text, and asks
    if one of them would.
  - zsh's `r`, `print -s` and `print -S`, which run or store a line of the history.
    A program of your own named `r` asks there too, `./r` does not.
  - The program behind `flock`, `strace`, `watch`, `setarch`, `prlimit`, `unshare`,
    `systemd-run` and `xargs` is read. `find` and `fd` ask where a word filled in at
    run time may be an action (`find . $X`).
  - A command written in an array subscript, and the helper program that an option
    of `sort`, `man`, `rg`, `ag` or `ack` names, are read too.
- **The terminal asks only about approvals a tool raised itself.** This is about an
  approval that names no session. One that came from another client of the gateway
  is no longer asked in the terminal; answer it in the web console.

### Fixed
- **Git in a confined turn: limits on the index and on memory.** `git_status`,
  `git_diff` and `git_commit` now limit how large the index of a repository may be,
  how much its names and their folders may come to, and how many files and folders
  a commit may have. On Linux each git of such a turn may take 2 GB of memory at
  most, and the answer says so when that was not enough. When git fails after a
  commit was made, or cannot tell, the answer says so. `git_diff` with a `base`
  that has no commit in common with `HEAD` says that.
- **`senior-unilp-manager`: an RPC provider's key stays out of error messages.**
  When a provider's refusal repeated the RPC URL or its key, `lp_read.py`,
  `lp_write.py` and `ratchet.py` printed it as it came, into the transcript and
  a cron job's log. The URL is now named by its host and the key shown as `…`.
- **GitHub work: small gaps after a change of the repository.** A saved answer
  is posted as soon as its repository is configured again, not up to 30 minutes
  later. A newly configured repository is no longer shown as read already, and
  a ticket of another one keeps saying why it waits. An answer is cleaned again
  after folder names were taken out of it, and a turn is also cancelled when its
  ticket cannot be looked up. See
  [`docs/github-work.md`](docs/github-work.md#see-it-and-stop-it).
- **Web console: the approvals panel no longer covers the page on a wide
  window.** From 1440 px the expanded panel stands beside the page, which makes
  room for it. In a smaller window it floats as before. See
  [`docs/web-ui.md`](docs/web-ui.md).
- **GitHub page: small gaps, in the web console and the desktop app.**
  - A ticket that changes its list while the command palette or another dialog
    is open keeps the keyboard: it is back at the ticket when that closes.
  - The page no longer says "No tickets yet", or that the opened ticket is not
    in the lists shown, while the tickets that need you could not be read.
  - With `work.github.poll_seconds` between 601 and 1199 the source line changed
    between "Reading" and "Waiting to read" twice per interval. It now goes by
    the length of the interval: over about 10 minutes it says "Waiting to read".
- **Web console: long confirmations can be scrolled in a low window.** This
  held only for those of the GitHub page.
- **Web console: the text follows the font size of your browser.** Sizes were
  fixed, so a larger default did not enlarge them.
- **Web console: a chat you scrolled up in stays where you read.** When its history
  was loaded again, as after an automatic compaction, the text jumped.
- **A cancelled write no longer disturbs the next one.** A turn or task that was
  stopped while it wrote to the session database could leave the write half open.
  The next one then failed, or saved what was left of it. A stop now waits until
  the write is undone, up to 5 seconds when the database is busy.
- **Files copied for a coding harness go with their session.** They were deleted
  only when you deleted the session yourself, and stayed on the disk when AgentOS
  removed an old one. Copies of a session that was reset before this update can
  still stay. See [`docs/acp-agents.md`](docs/acp-agents.md).
- **Trading: a token search reads unknown tokens together.** It asked the chain
  about them one after the other. When the node does not give a token's decimals,
  the guess is no longer saved for later searches.
- **`agentos gateway restart` finds a gateway on another port.** Without
  `--port` it looked at the config's port only, started a second gateway that
  could not run and waited a minute for it. `restart`, `stop` and `status` now
  use the port of the running gateway; `--port` still wins. After changing the
  port in the config, use `stop` and `start` to move the gateway. A gateway from
  `gateway start --config PATH` also keeps that config over a `restart`
  without `--config`. If a gateway runs but does not answer where `restart`
  looks, it says so at once.
- **A gateway started on a taken port ends.** `agentos gateway run` logged the
  error and stayed alive without serving anything. It now closes what it had
  opened, says which address it could not listen on and exits with code 1.

## [2026.12.30.post1] - 2026-12-30

### Added
- **`agentos cost` by day and by agent.** `agentos cost --daily` prints one row
  per day and `--by-agent` one per agent, for the last 7 days or the range you
  give with `--start-date` and `--end-date`, as a table, `--json`, `--csv` or
  `--export`. Days start in this machine's time zone unless you pass `--tz`.
  Every recorded call counts, so the row limit does not apply, and a day from
  before the first record reads "not recorded" instead of $0. See
  [`docs/usage-and-cost.md`](docs/usage-and-cost.md#group-by-day-or-agent).
- **Web console: set how many subagents an agent runs at once.** The form of
  an agent in Settings › Agents has a **Subagents at once** field. Leave it
  blank for the gateway's default. Until now this was only in Settings ›
  Advanced, as JSON.

### Changed
- **The OpenAI-compatible API refuses more parameters it cannot honour.** On
  `POST /v1/chat/completions` a parameter of the wrong type is now a `400` that
  names it, also when the parameter is otherwise ignored: a client that sends
  `"temperature": "0.7"` or `"max_tokens": 64.0` has to send a number and an
  integer. `audio`, `modalities` other than `["text"]` and `web_search_options`
  are refused instead of dropped. `"stream": null` now counts as left out, and
  names the API does not know are still ignored. See
  [`docs/http-api.md`](docs/http-api.md).
- **`git_commit` refuses where it would have to leave something out.** This is
  about turns confined to their workspace (see Security below). Where a commit
  hook would run, or where only the repository names a filter or how to sign,
  the answer says so and nothing is committed: commit there from your own turn
  or a terminal. A linked worktree works in such a turn only when the
  repository it belongs to is in the workspace too, and a repository with more
  than 500,000 files is refused. The git tools need git 2.26 or newer there.
- **`list_dir` looks at the first 5,000 entries of a folder.** Folders come
  before files, each by name, and a last line says when there are more. A
  folder with 30,000 files kept the call busy for half a minute.
- **A scheduled job says that it reads only in its workspace.** Adding or
  showing a job without a permission mode now names this next to the missing
  shell. Give the job a mode (`--mode auto`) if it has to read elsewhere. See
  [`docs/scheduling.md`](docs/scheduling.md).

### Security
- **Git and searches stay in the workspace in a turn you did not start.** The
  git tools and `glob_search` were not held to the agent's workspace there as
  `read_file` is, so somebody else in a chat, a program on the HTTP API or a
  scheduled job without a permission mode could get at files outside it. In
  these turns, and in every turn with `workspace_strict = true`, git now uses
  only a repository that lies wholly in the workspace, fetches nothing, and runs
  no hook and no program that only the repository names. Filters from your own
  git settings, such as Git LFS, still run. A search follows no link out of the
  workspace, and a refusal no longer says where a link leads. Your own turns
  (console, desktop, CLI, your direct messages, jobs with a mode) work as
  before. See
  [`docs/tools-and-sandbox.md`](docs/tools-and-sandbox.md#workspace-controls).
- **Git leaves out the files `read_file` refuses.** In the same turns
  `git_status`, `git_diff` and `git_commit` leave out credentials, files such as
  `.env` and `id_rsa`, and what AgentOS keeps for itself, and say so under the
  answer. This goes by where a file is and what it is called, so a secret in a
  file with an ordinary name is still shown.
- **Recall from an external memory provider follows the rule for `MEMORY.md`.**
  Group and channel chats, jobs with a session of their own and subagents get
  none; before, what it recalled could become part of a turn there. An agent
  whose provider did not start no longer reads or writes the memory of `main`.
  See [`docs/configuration.md`](docs/configuration.md).
- **Background commands and package managers get no keys of the gateway.** With
  the sandbox on, a command started with `background_process` could see the
  gateway's whole environment, provider keys included. It now gets what a
  command in the foreground gets. The package managers that install what a skill
  needs no longer see AgentOS's own keys either; your `PATH` is unchanged.
- **Download links of a paired device end with the device.** A link it was
  given could keep working for up to five minutes after you revoked the device.
  It now stops at once, also when the device is paired again, its token is rotated
  or the device file fails its integrity check. See
  [`docs/remote-access.md`](docs/remote-access.md).

### Fixed
- **A search pattern can no longer hold up the gateway.** `grep_search` and
  `glob_search` run in a process of their own. One that spends more than ten
  seconds on a single line or name, because of the pattern or a `.gitignore`
  rule, is stopped with an answer that says what to change. Before, every
  session waited for it.
- **Masking secrets takes no longer than the text warrants.** Some long texts
  without a secret in them kept the gateway busy for seconds, one message of
  100 KB for half a minute. This was in file and command output, error messages
  and log summaries. What is masked is the same.
- **A stopped command leaves nothing in the bubblewrap sandbox.** One that was
  cancelled in its first moments could go on running without anybody waiting
  for it.
- **Trading: a junk token that cannot be read is now hidden.** A token whose
  contract refuses to say what a wallet holds was never judged as junk, so the
  wallet's balances stayed marked `partial` for good. It is now hidden by the
  usual rule: unlisted, no real pool, never used by the wallet. A node or price
  source that fails does not get a token hidden.
- **Trading: a new liquidity position names its pool.** On a paired browser the
  **New position** form did not say which pool the deposit goes into, and the
  signing sheet read "NOT NAMED". The form now shows the pool with its fee
  tier, what is in it, the paired token's address and a warning when the pool
  runs a hook, and the deposit goes into that pool or is refused. With the pair
  or fee tier left open it takes the pool with the most in it, which can be
  another one than before. Until the pool is found nothing can be signed.
- **No second message about a helper whose result you already have.** When a
  turn waited for its subagent and answered you with the result, the chat still
  got a "Subagent X completed" line. It is now left out. When it cannot be told
  whether the answer reached that chat, the line is still sent.
- **A helper that is being retried is waited for.** When another helper of the
  same group finished while the retry was starting, the parent was told the
  group was done without it. The group now waits until the retry has started or
  failed.
- **A turn of a coding harness runs with the rights of whoever queued it.** A
  later follow-up to the same harness session could change the permission mode
  of a turn that was already waiting, and the other way round. Each queued turn
  now keeps its own sender's, also after a restart. An unattended API turn sent
  straight to a harness session follows `non_interactive_permissions`.
- **A retry cancelled while it starts no longer locks its helper.** The attempt
  could stay marked as replaced with no retry behind it, and refused messages
  until a new retry or a restart.

## [2026.12.30] - 2026-12-30

### Added
- **Desktop trading: make a swap recurring.** The receipt of a swap you just
  made on Base now has a "Make it recurring" button when you have no
  automations yet. It opens the DCA form with that token filled in and the
  first buy unchecked; nothing is created until you review it and confirm.
- **Groundwork for changes asked for on GitHub.** Nothing you can use yet: the
  config takes a `[work.change]` table that has no effect in this release, and
  `work.status` says `not_available` when it is switched on. Mentions are
  answered as before. See
  [`docs/github-work.md`](docs/github-work.md#changing-code).
- **Browser tool: see where links go.** A link in the page view was a name and
  a ref, so the agent had to click it, or run `eval`, to learn its address.
  `snapshot` with `urls: true` now adds the address to each link's line. It is
  off unless asked for, to keep the usual views short. See
  [`docs/features/browser.md`](docs/features/browser.md#where-links-go).
- **Browser tool: a screenshot the agent can use.** `screenshot` answered with
  a path in the engine's own directory on the host: `publish_artifact` cannot
  send a file from there, and in a strict workspace the `image` tool cannot
  read it, so the agent could not show the image and often could not look at
  it. The image is now saved in
  the session's workspace (`screenshots/browser-….png`) and the answer carries
  that workspace-relative path. See
  [`docs/features/browser.md`](docs/features/browser.md#screenshots).
- **Browser tool: scroll by an amount, sideways, and inside an element.**
  `scroll` moved the page 300 pixels up or down and nothing else. It now takes
  an `amount` in pixels (a large one reaches the end, for pages that load more
  as you scroll), `left` and `right`, and a `selector` for a list or pane that
  scrolls on its own. See
  [`docs/features/browser.md`](docs/features/browser.md#scrolling).
- **Browser tool: hover, forward and reload.** `hover` moves the pointer over
  an element, for menus and tooltips that only open on hover, and answers with
  what appeared. `forward` is the other half of `back`. `reload` loads the page
  again by opening its address rather than with the browser's own reload, which
  re-sends a submitted form without asking, so reloading an order confirmation
  would place the order again. See
  [`docs/features/browser.md`](docs/features/browser.md#reloading).
- **Ask an agent on GitHub.** Mention the agent's own GitHub account in an
  issue or pull request comment and it answers there, once. You name the
  repository, the agent and the people who may ask in the new `[work]` config
  section; it is off until you do. Each request becomes a ticket, a follow-up in
  the same thread reaches the same ticket, every run has a session of its own,
  and a restart neither loses nor repeats a reply. Ticket turns can browse and read
  files in the agent's workspace; search, history and diffs are not covered
  yet, and nothing on GitHub can change a setting or approve anything. See
  [`docs/github-work.md`](docs/github-work.md).
- **GitHub tickets that need you, on Home and in the Inbox.** A ticket whose run or
  reply failed was only listed on the GitHub page, while Home could say "All clear".
  See [`docs/web-ui.md`](docs/web-ui.md#attention-inbox).
- **A GitHub page in the web console.** It shows the tickets that need you
  first, with the next step; whether GitHub is being read, and when it is not,
  what to fix and how the fix takes effect; every ticket with its comments; and
  why each comment was accepted, refused or only noted. Stop a ticket there once
  the browser is unlocked. See
  [`docs/web-ui.md`](docs/web-ui.md#github).
- **A GitHub page in the macOS app.** **GitHub** in the sidebar (⌘⇧G) shows what
  the web console's page does: the tickets that need you, whether GitHub is being
  read and what to fix when it is not, every ticket with its comments, and **Stop
  ticket**. Where the app cannot prove that it is yours, it says why and what to
  do. See [`docs/desktop-app.md`](docs/desktop-app.md#github-work).
- **GitHub tickets that need you, all over the macOS app.** They are in **Needs you**
  in the toolbar and in its count, one click from the ticket; a new one sends one
  notification; and the menu bar item has a row with their number. "Nothing needs
  you" now waits until the gateway has answered for them. See
  [`docs/desktop-app.md`](docs/desktop-app.md#tickets-that-need-you).
- **Browser tool: wait for text or for an address.** `wait` took a selector or
  a number of milliseconds, so after a click that loads a result or sends a
  form the agent guessed a delay or polled with `snapshot`. `wait` with `text`
  now waits for that text to appear on the page, and with `url` for the address
  to match (a part of it, or a glob such as `**/receipt`). A wait that runs out
  says what did not happen and how to look at the page instead of the engine's
  bare `Wait timed out`. See
  [`docs/features/browser.md`](docs/features/browser.md#waiting).
- **Browser tool: switch, close and open tabs.** A link that opens a new tab
  moves the agent into it, and until now there was no way back: `back` does
  nothing in a tab with no history, and the page the agent was on stayed open
  and out of reach. `tab_switch` returns to a tab, `tab_close` closes one, and
  `tab_new` opens a tab of the agent's own (with a `url` it is a `navigate` in
  a new tab, so in attach mode the page you are looking at is left alone). An
  action that lands in another tab now says so and names both tabs. `tabs`
  lists id, active tab, title and URL, without the engine's CDP target ids. In
  attach mode `tab_close` only closes tabs the session opened with `tab_new`.
  See [`docs/features/browser.md`](docs/features/browser.md#tabs).
- **Schedule a daily job straight from the desktop first run.** The
  "You're all set" screen has a second button, "Schedule a daily job", next
  to "Start chatting". It closes setup and opens Scheduled jobs, where the
  "Morning briefing" template is one click away; nothing is created until
  you save a job there.
- **Client functions on the OpenAI-compatible API.** Send `tools` with
  `POST /v1/chat/completions` to replace the agent's own tools for that
  request, up to 128 functions. The agent's call comes back with
  `finish_reason: "tool_calls"` and nothing runs on the gateway: your client
  decides whether to run it and sends the result as a `tool` message in the
  next request. `tool_choice`, `parallel_tool_calls: false` and the legacy
  `functions` / `function_call` fields are accepted.
- **A log line for how long a microphone transcription took.** A successful
  transcription logs one `audio.transcribed` event with the provider, the
  upload size in bytes and `upload_ms`, `provider_ms` and `total_ms`. It
  holds no audio, transcript or key.
- **Trading: `trading.status` shows a refused-key pause.** When an endpoint
  refuses your key twice in a row, the background sync leaves that chain alone
  for a while. Each chain row now has `authPausedUntil` and `authPauseReason`;
  both are `null` when no pause is running.

### Changed
- **Trading sync re-reads the last 200 blocks instead of 10.** Ten blocks
  covered only a second or two on Base and Robinhood Chain, so a transfer an
  RPC node reported late could be missed. Blocks read twice are not booked
  twice.
- **Home leads with what needs you.** The web console's Home opens with the
  approvals, questions and other requests waiting on you, then finished work
  to review, each row a link to where it is dealt with; health and activity
  follow. It used to say "Nothing needs you" whenever the doctor report was
  clean, even with an approval waiting. It now reads "All clear" only once
  the doctor report and every list behind the Inbox have been read on the
  current connection and nothing waits. When one of those reads fails it says
  that it cannot confirm, and Refresh tries again.
- **`usage.cost` returns at most 500 rows unless you ask for more.** Pass
  `limit` (1 to 5000), or `agentos cost --limit <n>`. The most recent groups
  come first, `truncated` says whether more matched, and the total still covers
  every matching row.

### Security
- **Managed ACP worktrees: fewer ways for a repository to run a program.** The
  gateway's git calls no longer run hooks named in the repository's config or
  fetch missing objects from its remote, and removing a worktree no longer runs
  a clean filter planted there. A worktree with changes is still refused without
  `force`.
- **Trading: an RPC key no longer shows in a chain's error text.** When a
  provider's error repeated your key without the rest of the URL, a key in the
  URL's query (`?apikey=<key>`) could show in `authPauseReason`, and a key in
  the query or the path in the reason of a failed chain read and in the gateway
  log. The key is now removed as soon as the error arrives. A reason stored
  earlier is replaced by the chain's next sync.
- **Trading: an RPC key no longer shows in the liquidity cards' warnings.** The
  LP cards and the liquidity book read the chain through a client of their own.
  When a provider's error repeated your key, it could show in the warnings of
  `agentos trade lp positions` and of the liquidity book, and in the gateway
  log. The key is now removed as soon as the error arrives.
- **Desktop: the window cannot load `file://` URLs from another host.**
  Content shown in the app could name `file://<other-host>/...` in an image
  or other resource and make the OS connect to that host, which on Windows
  can send your credentials over SMB. Such requests are now cancelled in the
  main window and in Quick Ask. The app's own files still load.
- **`memory_search` no longer returns transcripts of sessions the caller may
  not read.** With transcript indexing on (`memory.session_source_enabled`),
  `source="sessions"` or `"all"` could return text from the agent's other
  sessions to a turn from the OpenAI-compatible API, or to an agent narrowed
  by `[session_access]`. Those hits are now dropped, as `session_search`
  already does. Curated memory and knowledge base hits are unchanged.

### Fixed
- **Gemini: `xhigh` and `minimal` thinking only go to models that take them.**
  `xhigh` went to every Gemini 4 model and `minimal` to any model; now `xhigh`
  is sent only to 4 Neon, 4 Hydrogen and Helium (others get `high`), and
  `minimal` becomes `low` on Gemini 4, 3.8 Flash and 3.x Pro, which do not list
  it. On 2.5 `low` is equivalent to `minimal` (both map to a 1,024-token
  budget). 3.8 Flash with thinking off gets no level at all. Checked against
  Google's documentation, not against the live API. The Gemini profile's c2 tier
  is now 4 Carbon (medium thinking) instead of the deprecated 4 Argon; saved
  configs are not changed.
- **A corrupt `usage.db` no longer breaks usage reports for good.** When
  SQLite reports the file as corrupt, the gateway renames it to
  `usage.db.corrupt-<UTC time>` beside the original, starts an empty
  `usage.db` and logs one warning, `usage_tracker.corrupt_db_moved_aside`.
  Nothing is deleted and reports start over. A locked, missing or unreadable
  file is not renamed.
- **A late reply's usage no longer lands in a session you reset.** When a
  stopped turn's reply finished storing after the session was reset, its
  tokens were added to the new session's totals. They are now left out.
- **A held completion notice goes to the chat it was held for.** On a session
  shared across channels, a helper's notice that waited for the running turn
  was sent to whichever chat spoke last. It now goes to the route from the
  moment it was held.
- **After a restart, old held wakes are not sent.** A helper result that was
  waiting for a parent turn from before the recovery age limit used to wake
  the parent about something long gone. It is now marked expired instead.
- **A retried helper does not leave its previous attempt running.** If the
  parent's call was cancelled just after a retry started, the attempt it
  replaced could stay open beside the new one. It is now stopped and closed
  in every case.
- **Trading: a trigger does not stay open on a leg that can never fill.** A
  trigger's order that failed after losing its link to the trigger left the
  fire open. The fire is now found by order id and settles with the order.
- **Trading: a finished order is never signed again.** The gateway also
  forgets its in-memory signing records once an order is final. Before, one
  record per order ever placed stayed until the gateway restarted, DCA buys
  and trigger fires included.
- **Trading: fewer timeouts while scanning long stretches of history.** A
  log request wider than 50,000 blocks now waits up to 30 seconds instead of
  10 before the window is halved and retried.
- **Desktop: a job's detail timeline uses the job's timezone.** The upcoming
  runs were computed in your local timezone, not the job's.
- **Trading: a liquidity deposit can pin its pool by id.** `trading.lp.add`
  ignored a `poolId` sent beside `token`, and refused one in a request signed
  by a paired browser. The deposit now goes into that pool or is refused, and
  the signing sheet shows the pinned pool.
- **A console that connects late is sent the paired-devices integrity
  alert.** `trading.integrity.alert` for a changed paired-devices file went
  out once, so with no console connected nobody got it. A console that
  connects while the file still fails the check is now sent it once.
- **Trading: a failed sync no longer uses up the hourly hidden-token read.** A
  wallet and chain whose sync failed waited another hour for its hidden tokens.
  It is now retried on the next regular pass.
- **A helper result sent to another chat no longer counts as your answer.** When
  the agent used the `message` tool to write to a different chat, the chat that
  asked got neither the answer nor a notice. It now gets the notice.
- **`/abort` and `/reset` in a channel send one message.** The extra "The task
  was cancelled before it finished." no longer follows the command's reply.
- **A turn recovery that fails no longer holds helper results until a restart.**
  The results are released, and `/ready` and the doctor stop reporting a resume
  in progress.
- **A helper can be retried after an interrupted retry.** A failed write or a
  restart in the middle of a retry could leave the earlier attempt refusing
  messages and further retries, and lose its result.
- **Daily usage uses the right timezone on hosts without a timezone database.**
  `usage.daily` could be an hour off across a daylight saving change. `tzdata`
  is now installed with AgentOS.
- **Web console: a failed Start no longer leaves an empty session in the list.**
  The New session page removes it when you change the agent or leave. A session
  whose first message may have arrived before the connection dropped is kept.

## [2026.12.27] - 2026-12-27

### Added
- **Run one agent on a different LLM provider.** Set `provider` and `model`
  on an agent (`agentos agents add analyst --provider ollama --model
  qwen3:8b`, `[[agents]]` in the config, or the Agents settings page) and the
  others stay on the gateway's provider. An explicit provider needs a model
  and bypasses the Pilot Router and the fallback chain. Missing credentials
  fail the turn; it is not retried on the gateway's provider. See
  [`docs/agents.md`](docs/agents.md#choose-a-provider-and-model).
- **Inspect nodes and run approved commands on them.** `agentos nodes` has
  `list`, `describe`, `approve`, `reject`, `approvals`, `remove` and
  `invoke NODE_ID COMMAND`, which calls the new RPC `node.invoke`. A command
  runs only when the node declares it, your approval holds it and the
  gateway's policy allows it. `clipboard.read`, `screen.capture`,
  `system.run` and `camera` commands must be approved by name with
  `--dangerous` and run only from the gateway's own machine.
- **A `node` tool for the agent, off by default.** With
  `[tools.node] enabled = true` the agent can list nodes and run `notify`
  and `clipboard.write` on a node you approved them for. It is offered only
  in a turn you typed yourself in the desktop app, the console or the CLI,
  never to a subagent, scheduled job, channel message or API turn. It never
  runs a dangerous command, and it is refused in Ask mode because it cannot
  ask you.
- **Pair a device for one machine's key, with its own token.** On a gateway
  with `[auth.devices] mode = "required"`, `agentos devices request` on the
  new machine queues its key for five minutes; `pending`, `approve` and
  `reject` on the gateway host decide, and the code that `approve` prints
  works for that key only. When the gateway uses token auth, a paired CLI,
  desktop app or browser keeps a device token of its own, which
  `agentos devices rotate-token` and `revoke-token` replace or suspend. A
  device token cannot authenticate a node or read `/metrics`.
- **`agentos devices revoke-sessions`.** The CLI command for
  `devices.session.revoke`: with `DEVICE_ID` on the gateway host, or with no
  argument on the paired machine itself, it ends that device's HTTP sessions
  and leaves it paired.
- **Plugins can add channels, tool approval checks, gateway methods and HTTP
  routes.** An enabled plugin can register a managed channel, one
  `before_tool_call` check that can require your approval in the web or
  desktop console, methods called through the RPC `plugins.call`, and JSON
  routes at `POST /api/v1/plugins/<plugin>/<path>`. Methods answer only the
  local owner, and routes only the desktop app's direct local connection;
  agents and paired devices are refused. A plugin channel allows direct
  messages unless its adapter sets a policy. Plugins still load only when
  named in `[plugins] enabled`.
- **Limit which models `X-AgentOS-Model` may pick.** Set
  `model_override_allowlist` in `[gateway.http]` to the exact model ids a
  request may choose; `[]` turns the header off. Left unset, any model the
  provider lists is allowed, as before. A model outside the list is refused
  with `403` (`model_override_denied`) before a turn starts.

### Changed
- **In Auto, a command it cannot read goes back to the agent before it asks
  you.** When the only reason to ask is that Auto cannot tell which program a
  command runs (`E="env -i ..."; $E pytest`, a function that runs `"$@"`),
  `exec_command` and `background_process` now answer `command_not_read` the
  first time: nothing runs, nobody is asked, and the agent is told to write
  each program out. What it sends next is decided like any other command.
  The same command sent again unchanged asks you as before. A command that
  cannot be undone, touches a protected path or is on your own warnlist
  still asks straight away.
- **A single tool result is capped at 8 MiB of characters by default.** The
  cap now also covers results from `tools.invoke` and a result replaced by a
  hook, which had no limit. It is far above what any built-in tool returns,
  so normal results pass unchanged.
- **Chat history shows which send produced a user message.** A user row in
  chat history now carries `idempotency_key`, the key the client sent with
  `chat.send`. Rows stored before this release have none. A database
  migration adds the column when the gateway starts.
- **A stopped turn ends by what was stored of its reply.** A stop waits up to
  five seconds for the reply write. If the reply was stored, it stays in
  history, its usage counts and a run whose whole reply was produced ends
  `completed`. If not, the run ends `cancelled` with
  `error_class: "reply_not_saved"`, and `task.cancelled` says so in
  `terminal_message`.

### Security
- **A helper's failure no longer puts session keys or provider errors in the
  chat.** The footer under a reply whose subagent did not succeed used to
  show the helper's session key, its terminal reason and the raw provider
  error. It now shows the helper's display name and a fixed phrase such as
  "failed" or "timed out". Two helpers of the same agent are numbered.

### Fixed
- **Fewer false Auto prompts for commands that read plainly.** Auto now
  reads a program under a directory the line itself sets
  (`W=/srv/checkout; $W/.venv/bin/pytest`), also when the assignment is not
  the line's first command and when the line has an `export NAME=value`
  written out; the patterns of a `case` statement, which the shell matches
  and never runs; and output sent to a file a command names
  (`ls > "out-$(date +%F).txt"`).
- **Fewer false protected-path prompts.** `$PWD/dev/...` is no longer taken
  for `/dev` when the command starts below the root and cannot have moved
  there, and a credential file's name inside the single-quoted pattern
  `grep` searches for (`grep -Ei 'lock|\.npmrc'`) is no longer taken for the
  file.
- **A reply that was not saved cannot turn up later.** A reply write that a
  stop gave up on before its commit began could finish later and land behind
  a newer turn's messages. That write is now refused for good.
- **Desktop: the schedule editor previews next runs in the job's timezone.**
  The preview was computed in your local timezone.
- **Web and desktop: clearing a job's timezone back to UTC is saved.**
  Before, the old zone was kept.
- **Desktop: one clear button in the session search field.** The field drew
  the browser engine's clear glyph next to its own.
- **Web: two messages with the same text are no longer mixed up.** A message
  you just sent is matched to its history row by its send key, so a repeated
  text does not attach to the wrong row.
- **Web: the session count stays right past the list limit.** When there are
  more sessions than the list loads, counts use the total the gateway
  reports, and deleting a session lowers it. A delete the gateway refuses
  now shows an error and keeps the row.

## [2026.12.25] - 2026-12-25

### Added
- **Choose the provider model per request on the OpenAI-compatible API.**
  Send `X-AgentOS-Model: <model id>` with `POST /v1/chat/completions` to run
  that request's turn on a model your provider lists, ahead of the agent's own
  model and the Pilot Router. It applies to that request only and nothing is
  stored on the session. An id the provider does not list is refused with
  `400` before a turn starts. Whoever holds the gateway token can pick any
  listed model, including a more expensive one.
- **End a paired device's HTTP sessions without unpairing it.** The new RPC
  `devices.session.revoke` ends every HTTP session of one paired device and
  leaves it paired. On the gateway's machine you name any device; a device
  ends only its own. A browser socket that came in on an ended session is
  closed. There is no CLI command for it yet.
- **Plugins can add tools.** An installed plugin is loaded only when you name
  it in `[plugins] enabled` (empty by default) and restart the gateway.
  Enabling a plugin runs its code inside the gateway with the gateway's
  authority, so enable only plugins you trust. A plugin's tools are named
  `plugin_<plugin>_<tool>`, cannot replace another tool, and follow the same
  tool policy as the rest. A plugin that fails to load adds nothing and does
  not stop the gateway. `plugins.list` and `agentos doctor` show what loaded.
- **Record which of a node's commands you approve.** The new RPCs
  `node.pair.list`, `node.pair.approve`, `node.pair.reject` and
  `node.pair.remove` keep your decision about what a connected node declared,
  for the paired device behind it. `screen.capture`, `camera.*` and
  `system.run` are approved only when you name them. Nothing can be invoked on
  a node yet, so an approval grants nothing today. It needs
  `[auth.devices] mode = "required"` and an unlocked vault.

### Changed
- **Desktop: Settings > Trading > Networks saves to `RPC_BASE_URL` and
  `RPC_ROBINHOOD_URL`.** The Base and Robinhood Chain fields show and save
  these two variables (in `~/.agentos/.env`), which the LP skill reads too.
  They now win over `trading.rpc_urls`: if you set both, the variable is the
  one used. An existing `trading.rpc_urls` entry keeps working while the
  variable is unset, and saving or clearing the field removes it.

### Security
- The wallet's two RPC variables are guarded like the `trading` settings: a
  console tab that was never unlocked can no longer write them, a `.env` in the
  gateway's working directory can no longer set them (put them in
  `~/.agentos/.env`), and environment listings mask their value, since the
  provider's key is part of the URL.

### Fixed
- **Claude Code CLI provider: a long tool wait is no longer cut off at 300
  seconds.** A tool call that waits longer than 5 minutes, such as
  `sessions_yield` with a long timeout, can now wait up to
  `tool_wait_timeout_s` under `[cli_providers.claude_cli]` (30 minutes by
  default) instead of being aborted by the CLI after 5 minutes.
- **A turn refused by a request hook ends as blocked, not failed.** When a
  request hook (a spend limit, a policy check) refuses a turn, its task now
  ends with the status `blocked` and the hook's reason, instead of `failed`.
  The web console and desktop app label it "Blocked", a parent agent waiting
  on that turn is told the reason, and a refused turn is not retried after a
  restart. Clients that read task events see `task.blocked` where they saw
  `task.failed`.

## [2026.12.22] - 2026-12-22

### Added
- **Activity Timeline.** The web console gains a Timeline page (`/timeline`)
  that lists what agents did, latest first: turns, scheduled runs, errors,
  subagents and coding agents, and approvals waiting on you. Open one session
  to see each tool call by name with how it ended, and its compactions. Tool
  arguments, results and messages are never shown.
- **`agentos auth status` names the xAI account.** It shows which account a
  login belongs to and, unless `--no-quota` is given, the subscription plan,
  percent used, period end and balances. A quota lookup that fails is reported
  as unavailable and does not fail the command.
- **Read X posts with your own X API key.** The new bundled skill `x_api`
  uses `X_API_KEY` (an X Developer Console Bearer Token, not `XAI_API_KEY`) to
  read posts by link, long posts and Articles in full, timelines, mentions,
  threads, quotes, lists, search over an exact time range, and post counts. X
  bills per item returned, so `--max-posts` and `--max-cost` are hard ceilings,
  `--dry-run` prices a call first, and related objects X also bills are off
  unless asked for. Read-only.

### Security
- An agent's own connection to the gateway (its shell's CLI, code it runs)
  now reaches only its own session and the sessions it spawned: reading,
  sending to, subscribing to, stopping or changing any other session is
  refused, and session lists, usage totals, harness listings, cron jobs,
  exec and plugin approvals and transcript search hold only those sessions;
  memory is its own agent's. It cannot start a session by naming its key (it
  creates one with `sessions.create`), and sees only the cron jobs of its own
  agent made from its own sessions. Other connections the gateway recognises
  as an agent's (a process it started without a token, a connection opened
  while an agent command runs) reach no session. Your own console, CLI,
  desktop app and paired devices are unchanged.

### Changed
- **Discord replies arrive as one finished message.** Like Telegram, a
  Discord channel now shows typing for the whole turn and then sends the
  complete reply, instead of live-editing a message that could read as cut
  off mid-sentence. Set `stream_replies = true` on the channel to keep live
  edits.
- **The Claude defaults move to Sonnet 5.6 and Opus 5.6.** On OpenRouter,
  Surplus and Bankr the Pilot Router's recommended c2 is Claude Sonnet 5.6 and
  c3 is Claude Opus 5.6, at the same prices as before. c0, c1 and images stay
  on Claude Haiku 5.5, which has no 5.6 version. OpenCAP keeps the 5.5 models
  until its catalog lists the new ones. Tiers you set yourself, and configs
  that already store the 5.5 models, are left alone. Direct Anthropic and
  Claude Code sessions know the size and price of both models. Anthropic
  offers Opus 5.6 only with 30-day data retention; an organization under zero
  data retention should set c3 back to Claude Opus 5.5.

### Fixed
- **A Claude session no longer gets stuck when its history was compacted.**
  Claude 5.6 refuses earlier thinking if anything before it changed, such as
  a compaction or a removed image. On OpenRouter and Anthropic the request is
  now sent again without that thinking instead of failing the turn.
- **Desktop: scrolling up in a Trade chat no longer sticks.** Once a message
  held a folded group of trade calls, the transcript redrew that group's
  header on every frame, and each redraw pulled the view back to the newest
  message (it also kept the CPU busy while idle). The header is now redrawn
  only when it changes. In every desktop chat, a wheel tick up also stops
  following new output at once, so a slow scroll up works while a reply is
  streaming.
- **New Discord channels receive direct messages.** The default `intents`
  for a Discord channel left out DIRECT_MESSAGES, so a bot set up through
  `channels add discord` or onboarding never saw DMs and pairing could not
  start. The default is now 38401, the same set the adapter uses. A channel
  that already stores `intents = 33281` keeps it: run
  `agentos channels edit <name> --field intents=38401`.

## [2026.12.20.post1] - 2026-12-20

### Changed
- **A scheduled job no longer waits for an approval nobody gives.** What a
  job's mode would ask about (an `rm`, a protected file, any change under
  `ask`) is refused at once, in the job's own run and in every subagent it
  starts, at any depth. The agent is told to take another way and the run goes
  on, instead of a prompt sitting in the approval queue until it times out.
  Trading approvals are unchanged.

### Fixed
- **Auto asks less often by mistake.** Four kinds of command no longer stop
  for approval: deleting a scratch file in `/tmp` on a line that also uses a
  plain variable (`-H "Authorization: Bearer $KEY"`, `echo "exit=$?"`); a
  program spelled `"$HOME/…/bin/tool"`; `git push … && git branch -d x`,
  where the `-d` is `git branch`'s, not `git push`'s; and
  `python3 -I -c '…'` after a download, which runs its inline code, not the
  download.

## [2026.12.20] - 2026-12-20

### Added
- **Usage by agent**: the Usage page breaks usage down per agent and refreshes
  live (#4478).
- **Learning review**: `agentos learning` and Settings › Learning surface
  recurring owner preferences and workflows for review (#4470).
- **The agent is told how to work with code.** The system prompt has a
  "Working With Code" section when file or search tools are on: read before
  changing, find the other uses of what changes, keep the change small and in
  the file's style, run the checks that cover it, and review with evidence.
- `grep_search` takes `ignore_case`, `context` and `output_mode`
  (`content`, `files`, `count`), and says when results were cut at
  `max_results`. `glob_search` takes `max_results` (default 200).
- `edit_file` takes `replace_all` (exact matches only) and returns the edited
  lines with context.
- `git_diff` takes `base` (the branch since it forked from a branch, tag or
  commit) and `stat` (the per-file summary).
- Bundled skill `code-review`: scope the change, read each hunk in context,
  verify a finding before reporting it, report by severity with `path:line`.

### Changed
- **`grep_search` and `glob_search` skip `.git`, `node_modules`, virtualenvs,
  caches and `.gitignore`'d paths.** A search from the root of a large
  checkout took minutes and returned copies of a file from other worktrees.
  Pass `include_ignored=true`, or aim the search at the directory, to search
  them.
- **`read_file` returns at most 2000 lines per call** unless `limit` is given,
  and says which lines of how many it showed.
- **`edit_file` and `write_file` refuse an existing file the session has not
  read**, or one that changed on disk since. The error tells the model to read
  it again.

### Fixed
- **Auto no longer asks about a program named by a variable the line sets
  first**: `P=/path/to/python; for q in a b; do $P script.py "$q"; done` is
  read as that path, so running a skill's script in a loop runs unasked. Any
  line that could change the variable, or that sets it to anything but a plain
  absolute path, still asks.
- **A tool loaded with `tool_search` can be called in the same turn on the
  subscription CLI providers.** Both CLIs read the tool list once, at start, so
  `x_search`, `http_request` and every other deferred tool was refused as
  unknown right after `tool_search` reported it loaded; a subagent, which has
  one turn, never reached them. On `claude_cli` the CLI is now told when the
  list changes and reads it again before it gets the `tool_search` result. On
  `codex_cli`, which ignores that notice, nothing is deferred: a request
  carries every tool, as with `tools.defer_loading = false`.

## [2026.12.19] - 2026-12-19

### Added
- Gateway method `trading.approvals.list`: everything the trading engine holds
  for the owner's decision in one list, whatever its kind.

### Fixed
- **Web console: every trading approval shows in the chat and the Inbox**, not
  only orders: an agent's DCA plan, price trigger or bracket now docks above the
  composer and counts in the Inbox badge, with its terms, **Approve** and
  **Reject**.
- The web card of a liquidity order shows the position, deposit, limits and range.
  It showed the position's raw liquidity as if it were a token amount.
- **A browser on Windows can pair with Windows Hello where it has no ES256**
  (no usable TPM, or Windows before 11 22H2). The console asked for an ES256
  passkey only, so the prompt failed there; it now takes an RS256 one too, for
  pairing, signing in and signed requests.
- **Auto mode no longer asks about `/dev` for a path that only ends in `dev`.**
  `ls projects/dev`, `ls ./dev` and `R=/repo; ls $R/dev` were read as the
  system's `/dev` and stopped for approval. A variable the command does not
  assign still counts as possibly empty, so `ls $UNSET/dev` still asks.
- **Auto mode no longer reads a quoted `|sh` in a search pattern as piping into
  a shell.** `grep "a\|bash -c" f` stopped for approval as a command that
  cannot be undone. A quoted pipe in `grep`, `rg`, `echo`, `printf` or `jq` is
  now text; one that `bash -c`, `eval`, `ssh`, `awk` or `$(…)` may run still asks.

## [2026.12.17] - 2026-12-17

### Added
- **Web console: approve a trade from the chat that placed it.** An order the
  trading engine holds for you now shows above the chat's composer and in the
  Inbox (with its badge), with its amounts, price impact, fee and time left. A
  paired browser approves or rejects it there with the passkey; any other
  connection is told to decide in the desktop app. Before, it showed only
  under Trading › Orders.

## [2026.12.16.post2] - 2026-12-16

### Added
- **Browser: the tab the agent is working in is marked.** In attach mode, or
  with `headless = false`, its title starts with `🤖 AgentOS · ` and the page has
  a frame with a label, until the turn ends. `[browser] tab_indicator = false`
  turns it off.

### Changed
- **`hello-ok.features.events` lists the events the gateway really sends**
  (#4333): the 62 names of the new gateway event registry (the
  `session.event.*`, `task.*`, `cron.*`, `trading.*`, approval, activity and
  setup events among them) replace the hand-kept list of 15. `agent`,
  `session.message`, `presence`, `heartbeat` and `cron` are gone from it:
  the gateway never sent them. The same list is exported as
  `src/agentos/gateway/contract/schema/_events.json`. A client that reads the
  list to decide what to listen for sees the new names.
- Deferred tool loading. `browser` is no longer deferred: when it is enabled
  and `agent-browser` is installed it is in the request from the first turn,
  subagents included. The stock gateway now defers 30 rarely used builtins.
  This reduces a request from 70 to 41 tool schemas (69 to 40 on a gateway
  where `browser` is hidden: not installed, disabled, or attach mode not
  confirmed).
- **Browser: unconfirmed attach mode hides the tool.** With `browser.cdp_port`
  set and `attach_confirmed` not, the `browser` tool is no longer offered to
  the model (every call was refused). `agentos doctor` reports
  `browser.attach.unconfirmed`, and the web console's Browser tab still names
  the setting.

### Fixed
- **Browser: the tool can be called under the Claude Code CLI provider and by
  subagents.** That CLI keeps the tool list it started with, so `browser`,
  loaded mid-turn with `tool_search`, was refused with "No such tool"; a
  subagent has one turn and never reached it.

## [2026.12.16.post1] - 2026-12-16

### Added
- **Web console: voice input in the composer.** The same microphone as the
  desktop app: with `AGENTOS_API_KEY` set on the gateway, a button left of Send
  records a take, shows a live waveform while you speak, and adds the text to
  the composer. Ctrl/⌘+Enter keeps the take, Escape discards it. A page that
  cannot record (plain HTTP off localhost) says so. The recorder, its state
  and the waveform drawing are now shared between the two; each keeps its own
  markup and wording (#4426).

### Changed
- **Desktop: ⌘Enter keeps a voice take.** While the composer is recording,
  ⌘Enter stops and transcribes, as the check button does (#4423).
- **Coding harnesses: only your own turns forward their files by default.** A
  `sessions_spawn(runtime="acp")` in a turn that answers anyone else (a channel
  contact, an API or hook caller, a scheduled job) no longer passes on that
  message's files. The agent can still name files in `attachments`. A spawn
  takes at most 60 MB of attachments (#4418).

### Fixed
- **Desktop: voice input says when Speech is switched off for the key.** A key
  whose owner turned Speech off in AgentOS Connect got "Could not transcribe
  the recording"; the app now names the cause and where to switch it back on.
  The gateway passes the service's 403 through instead of answering 502
  (#4423).
- **Permissions: Auto reads the command the shell will run.** A deletion now
  asks however it is spelled: quoted or escaped, behind a wrapper, inside
  `bash -c`, `eval` or a heredoc, or as an inline program that deletes files.
  Auto also asks, with the reason `cannot read what runs`, when the text does
  not show what will run (`eval "$(ssh-agent -s)"`, `bash -c "cd $DIR && make"`,
  `bash < script.sh`), so some commands that ran unasked now ask (#4419).
- **Coding harnesses: a spawn's images are read once, when it is checked.** The
  harness gets the image that was checked, even if the file changes before it
  starts. Deleting a harness session also deletes the copies made for it
  (#4418).

## [2026.12.16] - 2026-12-16

### Added
- **Desktop: voice input in the composer.** A microphone button records what
  you say, shows a live waveform while you speak, and puts the transcript in
  the composer. It is on when `AGENTOS_API_KEY` (an AgentOS Connect API key)
  is set for the gateway; recordings go through the gateway to the AgentOS
  speech service and are paid from the key's balance. `GET
  /api/audio/transcribe` reports which provider would transcribe (#4407).

### Changed
- **Gateway: a browser chat's wakes follow its unlock.** When the subagents of
  an unlocked chat's turn report back, the turn they wake runs at your mode
  (Auto at most), and so do the subagents it spawns, down the chain, like the
  chat's own turn and its subagents do. Each tool call still checks the unlock
  as it is then, a wake never keeps it alive, and after a gateway restart a
  wake runs locked. Goals, queued turns, turns sent to another session and
  scheduled jobs stay locked (#4402).
- **Web console: the agent chip is a full round avatar on phones.** In the chat
  header and on `/new`, the agent's avatar now fills the round chip instead of
  sitting in it as a small square; `main` keeps the AgentOS mark (#4405).
- **Web console: one agent filter for the Sessions list.** The funnel menu
  beside the heading is gone: the rail's agent switcher already filters by
  agent, and the filter box now also matches a session's channel and agent, so
  typing `telegram` lists the Telegram sessions (#4408).

### Fixed
- **Usage: Claude Code turns are priced at Anthropic's rates.** A turn on the
  `claude_cli` provider was estimated at the generic default ($3 / $15 for
  Haiku 5.5) or at another model's gateway rate, with cache reads at the full
  input price, so a subscription's usage showed several times its API value.
  It now uses the same list prices as a direct Anthropic session, the `haiku` /
  `sonnet` / `opus` / `fable` aliases included. Both providers now also price
  cache reads, cache writes and Haiku 5.5's higher rate past 100K prompt
  tokens. Calls already recorded keep the cost they were stored with (#4410).
- **Gateway: a browser chat's woken turn runs at Ask.** A wake that came after
  the chat's turn ended (its children reporting back) ran as nobody's turn:
  commands ran unasked, edits outside the workspace were refused and reads
  stayed in the workspace, and so did every subagent it spawned. It now runs
  at the chat's Ask, as the docs say (#4402).

## [2026.12.15] - 2026-12-14

### Added
- **Web console and desktop: switch agents from the chat header.** Pick another
  agent for the current chat without starting a new session (#4388, #4389).
- **Gateway: `sessions.list` can filter by agent** (#4392).

### Changed
- **Web console: a running turn's tool calls fold into one live disclosure**
  while the turn runs, the same as the finished-turn view (#4385).

### Fixed
- **Web console and desktop: agent switcher follow-ups** (#4393, #4395).
- **Docs:** clearer wording for the output of `agentos cost savings` (#4384).

## [2026.12.13] - 2026-12-13

### Added
- **Desktop: consecutive tool calls fold into one row.** Two or more in a
  message show as a single collapsed "N tool calls" row, with the call still
  running or how many failed; opening it shows them as before (#4380).

### Removed
- **Projects** and their CLI commands, tools and RPC methods. Upgrading drops
  shared project knowledge and grouping, keeping chats, pins and transcripts.
  Update the desktop app and gateway together. Trading chats now read wallet
  metadata, chains and limits from the gateway on each turn.

### Changed
- **Web console: Settings pages share one layout** for headers, cards, actions
  and saving. Apply is now Save, with "Unsaved changes" and Discard; the
  sidebar is regrouped, and the overview's card grid is now a setup checklist
  (#4374).
- **Pilot Router: the `openai` and `codex_cli` tier profiles move up a
  model.** `c0` `gpt-6-luna`, `c1` `gpt-6.1-terra`, `c2` `gpt-6.2-sol`, `c3`
  `gpt-6.3-astra`, all at `medium` thinking. `gpt-6.2-sol` and `gpt-6.3-astra`
  join the model registry at OpenRouter's rates, and the Codex CLI model list
  gains `gpt-6.3-astra`.
- Deferred tool loading. The stock gateway now defers 31 rarely used builtins.
  This reduces a request from 70 to 40 tool schemas.

### Fixed
- **Web console:** the agent chip shows the bare AgentOS mark, and the model
  picker sits beside the unlock control (#4375).
- **Desktop:** the "Stop — click again" confirm on an Automations card stays on
  one line (#4377).

## [2026.12.11] - 2026-12-11

### Added
- **Answer a coding agent's questions from the web console and the desktop
  app.** A question a harness (Claude Code, Codex, OpenCode) asks in the
  middle of its turn now shows as a form on the approval card and in the
  desktop's approval dialog, and the answers go back to it; before, approving
  sent no answer, and a required question was declined (#4367).
- **Web console: New session has the model route picker.** The route chosen
  there is pinned on the new session before its first message.

### Changed
- **`agentos cost savings --pdf` matches the Web UI's dark theme.** The report
  is redrawn on the console's dark surfaces with the lime accent on the
  figures that matter, and gains charts in the style of the Usage page: a
  paid-vs-saved donut and mix bar under the headline saving, a stacked
  paid/saved bar per day on a dollar grid, a savings-by-model donut, and a
  share-of-savings bar on every route row. Pages are numbered.
- **Web console: the New session toolbar fits a phone.** Agent, project, model
  route and lock fold to icons, and a locked chat shows its lock in the accent
  colour.

### Fixed
- **Model choices take effect on the Claude Code and Codex subscription
  providers.** `claude_cli` and `codex_cli` get a Pilot Router tier profile of
  their own (Haiku → Opus, GPT-6 Luna → GPT-6.2 Sol), so the router, its
  settings table and the chat bar's route picker work on them. Before, every
  route ran `[llm] model`, a model picked in the chat bar was replaced by it,
  and the picker named a model that never ran. An agent or session model
  the CLI cannot run is skipped instead of failing the turn, and catalog
  spellings such as `claude-haiku-5.5` are converted. The provider form
  lists the CLI's models before the provider is applied, and the desktop
  app shows the Anthropic and OpenAI marks for them (#4371).
- **Setup wizard: y/n questions wait for Enter.** The Enter pressed after `y`
  or `n` no longer lands in the next question and silently answers it No
  (#4369).

## [2026.12.10] - 2026-12-10

### Added
- **Coding-agent (ACP) harnesses get your attachments.** Files attached to the
  message go with a `sessions_spawn(runtime="acp")` task (images inline, other
  files as links; `forward_attachments=false` keeps them back), `attachments`
  adds more by path, and a chat turn into a harness session no longer drops
  them (#4360).
- **Web console: the composer's model list has a search field,** as the
  desktop app's does.
- **Web console: model settings are picked from the provider's own models,**
  with a search field: the provider's model, the judge model and every Pilot
  Router tier. An id the list does not have can still be typed.
- **Web console: Trading has an Automations view** for DCA plans, price
  triggers and brackets, which sat at the foot of Orders with one line each.
  It groups them by state, follows the wallet picker, and shows each one's
  figures and run history.

### Changed
- **Web console: Settings sits in the Overview group of the Pages list,** not
  at the foot of the pane where it was easy to miss.
- **Web console: Settings › Models & routing is now "Providers & Routers".**
- **Web console: a coding-agent (ACP) card shows the harness's brand mark,**
  as the desktop app does: Claude Code, Codex, Gemini CLI and OpenCode get
  their logo on the spawn card and the completion card, other harnesses a
  monogram. The spawn card also names the harness in its title.
- **Web console: a message's copy action is a quiet icon beside its time,**
  without the bordered pill or a hover fill around it.

### Fixed
- **Web console: "Copy path" in the Files tab shows the same link icon as the
  desktop app,** not the two-sheet copy glyph.

## [2026.12.9] - 2026-12-09

### Changed
- **Desktop: the app ships only runtime packages and a minified bundle**
  (#4320).

### Fixed
- **Auto no longer asks about `/dev/null` arguments or cleanup of scratch
  files in `/tmp`.** An `rm` of a direct entry in `/tmp` or `/private/tmp`
  runs unasked; the directory is matched as written, so a link, `..` or
  subdirectory still asks.
- **Gemini gets only the reasoning efforts and URL paths it accepts**
  (#4344).
- **Desktop: the session disclosure arrow is spaced off the state dot**
  (#4346).

## [2026.12.8.post1] - 2026-12-08

### Changed
- **Desktop: the gateway is ready sooner, update checks run hourly.** A
  gateway the app starts is asked whether it is ready every 100 ms for its
  first 2 seconds (then every 400 ms, as before), and a gateway already
  running is found while the app still checks the `agentos` CLI rather than
  after. The app and engine look for a new release 15 seconds after launch,
  when the window comes to the front or the Mac wakes from sleep (at most
  once a minute) and every hour instead of every 5 minutes, so a release can
  take up to an hour to show while the app sits in the background.

### Fixed
- **Auto no longer asks about a download that an inline program only reads,
  and "Always allow" is offered only where it is remembered** (#4336):
  `curl -o a.json … ; python3 -c 'json.load(open("a.json"))'` used to be
  asked about as "running a download", once per command, though the
  interpreter runs the program written in the command and the download is its
  data. Auto now asks only when the interpreter after a download is handed a
  script file or reads stdin (`curl -o x.sh … && bash x.sh`,
  `wget … ; python3 x.py`, `… ; python3 -`); `python3 -c`, `sh -c`,
  `node -e`, `perl -e`, `ruby -e` and a heredoc run unasked. `curl … | sh`
  and `curl … | python3` ask as before. And a prompt for a command an
  approval cannot be remembered for (anything but a delete) no longer shows
  **Always allow**, which was accepted and then asked for again on the next
  command.
- **A reply to your console and a goal's next turn keep your permission mode**
  (#4331): the reply to a request your console turn sent another session,
  arriving after that turn ended, and every turn of a `/goal` on your console
  used to run with no mode, so a coding harness they messaged asked before
  every command under Auto. Both are now turns of your chain, under the
  ceiling of the turn they follow from, like the wake after a subagent
  reports. Turns anyone else started, and anything after a gateway restart,
  are unchanged. `docs/approvals-and-permissions.md` gains a table of what
  every such turn inherits.
- **A follow-up to a coding harness keeps the mode of the turn that spawned
  it** (#4329): when a harness you started from the console reports back, the
  turn that wakes your session is part of your chain again, as it already was
  for a subagent. A follow-up your agent sends the harness from it runs under
  the same mode as the spawn (`auto` under Auto) instead of falling back to
  `[acp] permission_mode` and asking before every command.
- **"Allow and switch to Auto" on a harness prompt switches the harness**
  (#4329): the rest of that harness turn runs under `auto`, so ordinary edits
  and commands stop asking (compound commands that "Always allow" cannot
  remember included) and a command that cannot be taken back still asks. It
  used to remember one command at most and keep asking. The switch is for that
  harness session's turn only, never the chat's own mode, and is not offered
  where it would change nothing: a turn already under `auto`, a locked browser
  chat's harness, a scheduled job's harness.

## [2026.12.8] - 2026-12-08

### Added
- **Desktop: Luma does more.** The pet now reads while the model thinks and
  runs while a tool runs, jumps when an order fills, a scheduled job or a flow
  finishes, runs left or right the way you drag her, jumps on three quick
  clicks, plays her whole fall when something fails and stays sitting, runs
  faster with more turns streaming, fidgets when left idle, and says what
  happened in a small speech bubble (an order filled, a job done, approvals
  waiting, the gateway down).

### Fixed
- **A follow-up to an idle subagent runs on its spawn route** (#4312): it gets
  the same elevation, workspace, deny list and depth as a follow-up sent while
  the subagent is still busy, instead of a bare route that could refuse files
  the subagent had just read.

## [2026.12.7.post3] - 2026-12-07

### Added
- **Desktop: Mark all read in the Needs you panel.** The toolbar popover gets
  the same "Mark all read" as the web console's Inbox: it marks every finished
  run and failed or held-back scheduled run read on the gateway, up to the
  list's time, and leaves approvals and questions, which wait for an answer.

### Fixed
- **An unlocked browser chat's subagents work like the desktop's.** While a
  browser chat is unlocked, its subagents at every depth run at your
  configured mode (Auto at most), not only the direct one, and what they ask
  about comes to you as a prompt the browser answers instead of being refused
  as unattended. Locked, every depth runs at Ask as before.
- **A browser chat's nested subagents ask instead of being refused.** A
  subagent's own subagent in a chain a browser chat started lost the chat's
  Ask and ran as nobody's turn: file reads were confined to the workspace and
  every prompt was refused. It now runs at Ask like the first subagent, as
  `docs/remote-access.md` describes.
- **Web console: session list rows line up.** Every row keeps a disclosure
  gutter, so sessions with and without child sessions start in the same
  column, and the child-session count hides with the time while the row's
  "…" button shows, instead of peeking out from under it.
- **`agentos upgrade` no longer crashes with `ImportError` after installing**
  (#4303): the gateway is restarted and verified from a fresh process.
- **A new web session can be unlocked before its first message** on a paired
  browser (#4305).
- **A spawn group's summary keeps its subagents' refused tools** when it is
  read while a child is reporting (#4302).

## [2026.12.7.post2] - 2026-12-07

### Added
- **Worker runs** (#4274): managed worktrees can be prepared from
  `.agentos/worktree.toml` (a setup command always asks first); idle
  `persistent` harnesses hibernate and come back; `sessions_spawn(retry_of=...)`
  replaces a failed child; subagents report progress with `set_status`;
  a denial can carry a reason and a team coordinator can deny; Claude Code and
  Codex quota windows hold back scheduled runs; a "needs you" inbox; line
  notes on a session's diff. Migration `V028` adds the inbox and diff-note
  tables.

### Security
- Approval rows are bound to the gate that asked, agent approval requests are
  limited, and the gateway's own git calls run no repository code (#4274).

### Fixed
- **Approval cards no longer offer answers that change nothing.** In a paired
  browser's locked chat, **Allow and switch to Auto** was taken and the next
  command asked all the same (the chat runs at Ask until its passkey unlocks
  it), and with the sandbox off **Always allow** under Ask, or on any patch,
  was never read back. The gateway now marks such a prompt (`noModeSwitch`,
  `noAlwaysAllow`) and the console and the desktop app leave those buttons
  out; in a locked chat, **Allow and unlock this chat** is the one-touch way
  to stop the asking.
- **The web chat names the model that ran** when an agent's or session's own
  model beats the router's pick, and a subagent completion card shows the
  answer text instead of `[object Object]` (#4299).

## [2026.12.7.post1] - 2026-12-07

### Fixed
- **Two sessions no longer wait on each other until a timeout.** When one
  session asked another and waited for the answer, and the other then waited
  for the first with `sessions_yield(session_key=...)`, each waited on the
  other until a wait timed out (300 s by default), most often two `peers`
  subagents told to answer "once the other has written". That wait is now
  refused at once, as the other two ways of waiting already were, and the
  result says to end the turn so the message can arrive. A wait for a session
  that is not one's own subagent still waits, and its result now says it
  waited for a turn to end, not for a message.
- **The CLI on the gateway's machine no longer turns into "an agent" after a
  second gateway start.** A `gateway run` that found a gateway already
  running (or the desktop app starting one beside a gateway started from a
  terminal) rotated `wallets/operator.secret` before it lost the pid lock
  and exited, leaving the running gateway with a secret nobody had: every
  owner command from your own terminal (`config reload`, `wallet unlock`,
  `devices pair`, `console --unlock`) then failed with "… is the user's
  action; an agent cannot do it" until a restart. The file is now written
  only by the gateway that holds the lock.
- **`agentos devices pair` opens a vault that is not open yet.** After a
  gateway restart the vault stays shut until something uses it, so pairing
  asked for the vault password and then refused with "Unlock the vault
  first". The password it asks for now opens the vault (an `auto` vault
  opens from its stored password first); a vault you locked with
  `agentos wallet lock` stays locked, and the error says how to unlock it.
- **Desktop app: switching between Managed and External keeps the
  connection.** An external probe still running when you switched to
  Managed could land its "No gateway answering" over the local gateway that
  had replaced it, and a forced stop's late exit could do the same; both are
  ignored now. Switching an adopted local gateway to External at another
  address now connects there instead of staying on the local one, and saving
  a new External address or token reconnects at once. An External gateway
  that did not answer has a **Reconnect** button in Settings › Gateway, so
  it no longer takes quitting the app to try again.

## [2026.12.7] - 2026-12-07

### Added
- **An agent can steer, stop or cut in on a session it started.**
  `sessions_send` takes `mode`: `followup` (default) waits its turn, `steer`
  is read by the turn running there at its next step, `preempt` stops that
  turn and runs next, keeping what others queued. The new `sessions_cancel`
  stops the turn running on a session (and what that turn started), or with
  `task_id` takes back a message of the caller's that is still queued. These
  work on the sessions an agent spawned and never on a turn you started
  yourself; a `steer` also needs the running turn to hold no more authority
  than the sender. A mode that does not apply is sent as a followup and the
  result says why (`mode`, `requested_mode`, `mode_reason`). `[session_access]
  control` (`tree` by default, `pairs` with `control_pairs`, or `none`) sets
  who may, for every agent including the one on your console. A turn a
  person started (console, chat channel, schedule, webhook, API) is never
  steered or stopped by a session, on a subagent's session either; for the
  same reason `subagents kill` and a `steer` to a coding-harness session no
  longer cut such a turn short (kill is refused until it ends, the
  steer is sent as a followup), and the `acp` tool's `cancel` and `close`
  are refused the same way when an agent calls them. A `steer` to a
  coding-harness session now stops only the turn that was running and keeps
  what is queued behind it (it used to cancel the whole queue, a message
  somebody had typed into the harness included); a turn that took a message a
  person steered into it is theirs from then on. When a session other than
  the parent stops the parent's harness turn, the parent gets a `cancelled`
  completion that names it (`stopped_by_session`). The `acp` tool's `cancel`,
  called by an agent, now stops only the running turn and keeps what is
  queued behind it (it used to cancel the whole queue); `agentos acp cancel`
  and `acp.cancel` are unchanged. `subagents kill` and `acp` `close` end the
  session and report how many waiting messages from a person they dropped
  (`dropped_person_messages`). See
  [Sessions](docs/sessions.md#steering-and-stopping-another-session).
- **A `debate` skill.** Two sessions argue opposite sides of a question for
  a set number of rounds and the agent that started it writes the synthesis:
  moderated (it passes each argument on) or direct (subagents spawned with
  `peers=true` message each other). The
  [architecture page](docs/architecture.md#messages-between-sessions) now
  shows how a message between sessions travels and who may steer or stop
  another session's turn.
- **A message between sessions survives a restart.** One still queued when
  the gateway stopped is queued again on the next boot and answered as usual;
  one whose turn had started is not run twice, and its sender is told it was
  abandoned. A request whose sender can no longer take the answer, and a
  message to a paired chat whose pairing was revoked, are not run again. A
  turn another session started is no longer resumed as if a person had asked
  for it. See
  [Sessions](docs/sessions.md#messages-across-a-restart).
- **Subagents can work as a team.** `sessions_spawn(peers=true)` puts the
  subagents one session spawns that way in a group: each can list the others
  and the parent (`sessions_list`) and message them (`sessions_send`). They
  do not read each other's transcripts, and do not steer or stop each other's
  turns unless `[session_access] control = "pairs"` names their agents;
  nothing outside the group opens, and `[session_access]` and
  `subagents.allow_agents` still apply to every send. Off by default. See
  [Sessions](docs/sessions.md#subagents-that-talk-to-each-other).
- `sessions.changed` is sent with `reason: "lifecycle"` when a session is
  closed, archived or opened again, so a client learns that a session stopped
  taking messages even when its status did not change.
- **Web console: a lock chip for a paired browser's chats.** On a browser
  passkey session the composer shows **Locked · Unlock** or **Unlocked · N min
  · Lock now** for the open chat. *Unlock* signs `chat.unlock` with the
  passkey after a sheet that says what it grants (the gateway's permission
  mode, until the chat has been idle for its set minutes) and what it does not
  (money, keys and settings still ask each time); those terms are signed, and
  the sheet is shown again if the gateway's changed. *Lock now* sends
  `chat.lock`. The minutes left count down from the gateway's own clock. The
  open chat's own approval cards for commands add **Allow and unlock this
  chat**: the signed answer carries `unlock: true` and the unlock terms beside the approval's
  digest. The desktop app,
  a console on the gateway's own machine and an older gateway show nothing
  new. See [Web UI](docs/web-ui.md#locked-and-unlocked-chats-paired-browser).
- **`auto`, a permission mode for coding harnesses that asks only before a
  command that cannot be taken back.** `[acp] permission_mode`,
  `agent_permission_modes` and `owner_worktree_mode` take `auto`: a harness
  edits and runs commands without asking, and a command the turn's own shell
  asks about in Auto (`rm`, a force push, `git reset --hard`, `curl ... | sh`,
  SQL that drops data, ...) comes to you, as does the harness changing its own
  session mode. With nobody to ask, that one command is rejected and the
  harness goes on. See [ACP agents](docs/acp-agents.md#permission-modes).

### Changed
- **A spawn group's wake of its parent is a delivery between sessions.** The
  wake that tells a parent its subagents are done is now a row of the same
  durable outbox that carries replies between sessions (`turn_deliveries`,
  kind `subagent_wake`) instead of a table of its own. Nothing changes in
  when a parent is woken or how often: once per spawn group, across restarts
  too. Migration `V027` copies the rows of `subagent_wakes` over at the next
  gateway start, the wakes still owed and the ones already sent alike, so a
  wake that was under way before the upgrade is sent once after it; the old
  table is kept, unused, and rolling `V027` back writes the wakes back to
  it. To go back to an earlier release, roll `V027` back before you start
  it: the old table still holds the wakes as they were at the upgrade, so
  without the rollback a wake already sent since then can be sent again.
  Two things an operator can notice: the log events of a wake's retries
  are the outbox's (`turn_outbox.delivery_failed`,
  `turn_outbox.dropped_after_retries`, `turn_outbox.pruned`, each with
  `kind=subagent_wake`) rather than `subagent_wakes.*`; and the thirty
  minutes a wake has to reach its parent count from when the children's
  results were written, no longer from when the parent started waiting, so
  subagents that ran longer than that no longer lose their wake to a single
  failed attempt.
- **A message from the session that spawned you says so.** The
  `<peer_message>` frame around a message between sessions carries
  `relation="parent"` when its sender is the session that spawned the
  receiver, a subagent and a coding harness alike, and a subagent's prompt
  then describes the message as work its parent is handing it instead of a
  request from a peer. The gateway reads the relation from the receiver's own
  record; no tool parameter sets it and text inside the frame cannot. Every
  other sender's frame is unchanged, and so is what such a turn may do: no
  more tool access than the sender had.
- **A parent's follow-up to a coding harness is a message between sessions.**
  `sessions_send` (and `subagents steer`) from the session that spawned an
  ACP harness now travels like every other message between sessions: the
  harness reads the text inside a `<peer_message from="..." ...>` frame that
  names the parent and says `relation="parent"`, and the row in the harness
  session's transcript records the parent as its sender. Before, the parent's text was the harness's bare
  prompt, with nothing saying who sent it. Only the task given at spawn is
  still an unframed prompt. What the turn may do, who answers its permission
  prompts, how its result is reported back, and what a `steer` stops are
  unchanged.
- **`subagents steer` now reaches the running turn.** The message is handed
  to the turn running on the subagent, which reads it at its next step. Before,
  it only queued a turn behind the running one, so a steer arrived after the
  work it meant to change. When the subagent is idle, its turn takes no
  steering, or it may do more than the caller, the message still runs as the
  subagent's next turn and the result says so (`mode: "followup"`,
  `mode_reason`).
- Deferred tool loading. `sessions_cancel` joins the deferred set, which now
  holds 35 rarely used builtins; deferral cuts a stock request from 74 to 40
  tool schemas.
- **`sessions_send` now waits for the other session's answer.** A message to
  another session is a request by default: the call waits up to 30 seconds
  (`wait_seconds`) and returns `replied` with the final answer of the turn it
  started. An answer that comes later starts a turn in the sending session
  instead (`pending`; `sessions_yield(task_id=...)` waits longer in the same
  turn). Before, the call returned `queued` at once and nothing came back, so
  an agent that used `sessions_send` only to notify now gets an extra turn per
  message. Pass `expect_reply=false` to keep the old behaviour. An exchange is
  bounded by `[session_access] max_exchange_hops` (8) and
  `max_exchange_messages` (32), which also count messages sent by subagents
  and wakes of the turns in it. See
  [Sessions](docs/sessions.md#getting-an-answer-from-another-session).
- **A coding harness follows your permission mode in `[acp] allowed_cwds`
  directories too, and Auto means Auto.** For a chain you started yourself,
  with `[acp] owner_worktree_mode` unset, a harness whose `cwd` is under a
  directory you listed in `allowed_cwds` now follows the turn's mode as a
  managed worktree does. Before, it kept `[acp] permission_mode` and asked about
  every edit, command and read while the turn itself ran at Auto. Under Auto
  such a harness, and one in a managed worktree, now runs as `auto` where the
  worktree was `approve-all`: it is asked about nothing but a command that
  cannot be taken back. A `harness_mode` that stops the harness asking
  (`bypassPermissions`, `full-access`, ...) therefore needs Bypass or an
  `approve-all` of your own now. Bypass is `approve-all`, Ask keeps
  `permission_mode`; the live workspace, a chain you did not start and an
  `owner_worktree_mode` or `agent_permission_modes` entry you set are unchanged.

- **From a paired browser, the agent asks before it changes anything until
  you unlock the chat with your passkey.** With `[auth.devices] mode =
  "required"`, a chat turn a browser's session starts runs at Ask whatever
  `[permissions] mode` says (reads run; every edit and every other command
  asks), and so does the work it starts. `chat.unlock`, signed, or **Allow and
  unlock this chat** on an approval card (`unlock: true` on the signed answer)
  lets that one chat, for that browser's sign-in, run at your configured mode
  until it has had no turn from that browser for `[auth.devices]
  unlock_idle_minutes` (default 15; `0` turns unlocking off) or for
  `unlock_max_hours` at most (default 8). It also ends on `chat.lock`, sign-out,
  revocation, a reset, cut or deleted chat, a config change that turns
  unlocking off (a lower limit shortens live unlocks) and a gateway restart,
  and takes effect at the running turn's next tool call. The signed request
  names the terms the console showed (`mode`, `idleMinutes`, `maxHours`; on an
  approval answer `unlockMode`, `unlockIdleMinutes`, `unlockMaxHours`) and is
  refused with `chat.unlock_terms_changed` when they changed; the status
  carries the gateway's clock (`now`); an unlock grants no more than the mode
  and limits it was signed for. Goals, scheduled jobs and queued turns run at
  Ask, and a coding harness that any work from a browser chat starts or drives
  (subagents at every depth, goals, sent and queued turns, jobs) runs under the
  `[acp]` mode `ask` whatever `[acp] permission_mode` says, except for the
  browser's own turn and its subagents while the chat is unlocked (read at each
  harness turn). Input to a background process is decided as whole lines
  (written in parts or continued with a backslash, at most 64 KiB), and its
  approval names the process and the action.
  Changing the two settings needs no restart. While a chat is unlocked, a script in the console page holds the
  same sign-in and can keep the unlock alive with its own turns up to
  `unlock_max_hours`; lock the chat, sign out or revoke the device to end it.
  A browser on Auto or Bypass sees one unlock prompt per sitting where it saw
  none; the desktop app, the CLI and a console on the gateway's own machine
  are unchanged. See
  [Remote access](docs/remote-access.md#chats-from-a-browser).

- **Input to a background process is decided like a command.** `process`
  write, submit and end of input run unasked only for a turn of the same
  standing as the one that started the process, whose mode now allows both
  the process's command and the line sent (the whole line, when it was
  written in parts), at an elevation no lower than the start; otherwise they
  ask, or are refused with nobody to answer. The prompt names the process, and
  its approval is spent on that process only. A turn of another standing (a
  browser's chat, an agent connection) neither reads nor feeds a process it did
  not start. `git_commit` (which runs the repository's hooks) and
  `install_skill_deps` (which runs a package install) now take the same
  decision as `exec_command`: under Ask they ask, and a `git_commit` prompt
  names the files it commits.

- **An older config is moved onto the permission modes when it loads.** A
  config with `permissions.default_mode = "full"` or `"on"` and no `mode` gets
  the `mode` it already meant (`bypass`, `ask`). A file
  last saved by 2026.12.4 or earlier also loses `permissions.owner_dm_mode =
  "on"` and `[acp] owner_worktree_mode = "approve-all"`, the defaults those
  releases wrote into every saved config: your direct message follows `mode`
  again (never above `auto`, as the old `on` behaved), and a worktree harness
  follows the turn's mode. Without this, the old `on` read as Ask and asked
  about every file change and command in your DM. The file is backed up before
  it is rewritten. See
  [Approvals and permissions](docs/approvals-and-permissions.md#migrating-from-the-older-settings).
- **The web console calls scheduled jobs "Scheduled jobs".** The page that was
  labelled Automations now uses the same name as the desktop app, the CLI
  (`agentos cron`) and the config (`[scheduler]`). The `/automations` URL is
  unchanged.

### Fixed
- **Stop ends a team coordinator before its wake can run.** When you
  stopped a chat whose subagent coordinator was waiting for its team, a wake
  that was being queued for the coordinator at that moment could still run a
  turn on it while the stop was busy cancelling the specialists, most easily
  on a slow disk. The stop now closes such a coordinator to wakes first: the
  wakes it is owed are dropped, and one queued since the stop looked is
  stopped before it runs. The same holds when a session's turn is replaced
  (`preempt`) or a subagent is reported while its team still works.
- **An order's signing authority is held in the engine's memory, not in the
  order row.** `TradingService._signing_authority` read the last two of its
  four authorities off the row's `initiator` (`agent` -> the agent's guardrail
  policy, `manual` -> the operator's session), safe only because the order's
  seal covers `initiator`. The engine now records in memory what each order
  was placed under when it places it -- the guardrails' verdict for an agent
  order, the operator connection for a manual one -- and the signer reads
  those two authorities from that record alone: a row whose `initiator` was
  rewritten is not signed even with `initiator` dropped from the seal terms,
  on every path to the key (`_place`, `_decide_batch` -> `_run_legs`,
  `approve` -> `_run_legs`, and a DCA loop's leg). An order with no record --
  an order in flight across a gateway restart, whose record is lost with the
  engine that placed it -- fails with `trading.no_signing_authority` instead
  of signing silently. A mandate's run now follows its order by order id, so
  a failed leg whose `mandate_id` is gone no longer leaves the run `pending`
  forever.
- **A paired-devices file found tampered now ends the connections devices
  already hold.** A device admitted while the vault was locked (before the
  file's seal could be checked) kept its open connection, and the calls it
  could make on it, after the unlock showed the file had been changed outside
  the gateway. Every call from a device's connection now asks whether the
  device still stands and is refused with `device.revoked` when it does not,
  and no frame goes to such a connection, whichever way the vault was opened.
  Device sessions end at once; each connection gets the integrity alert
  (raised once) as its last frame and is then closed in the background, so no
  unlock, handshake or call waits on a device's socket. The desktop app's own
  connection stays open. Paired devices on an intact file are unaffected. See
  [Remote access](docs/remote-access.md).
- **A paired browser's unsigned chat message is no longer a turn you started
  yourself.** With `[auth.devices] mode = "required"`, a browser's passkey
  session signs every write, spend and reconfiguration, but a plain
  `chat.send` / `sessions.send` from it ran as the owner's own console turn:
  a setup change the agent proposed applied at once, Auto's judge read the
  message as your request, and the agent could set up script, elevated or
  delegating scheduled jobs and start an owner-rooted chain. Such a turn now carries
  no operator origin and records the browser session as who asked, for itself
  and for the work it starts: the proposal waits for a signed approval and a
  command the mode asks about waits for a signed answer. The same holds for a
  goal the browser sets or resumes (`goal.command`), also on a session where
  you are chatting at that moment; a goal it set keeps that standing when you
  resume it (set it again to run it as yours). Its message no longer steers a
  turn of yours (from any surface, a goal or wake included), whether it was
  sent while that turn ran or left waiting for the next turn: it runs
  afterwards as its own turn. It still steers turns of the same standing, the
  unsigned turns of any paired browser's session. `chat.inject` is now a
  signed request for a browser.
  The turn still runs at `[permissions] mode`, so under Auto or Bypass the
  commands that mode allows still run without asking; set `mode = "ask"` when
  you use the console from a browser elsewhere (capping these turns is
  tracked in #4255; text written unsigned that later turns read, in #4256).
  A signed send, a desktop app or CLI paired with its own key, and the
  console on this machine are unchanged, except that a console tab that was
  never unlocked (`agentos console --unlock`) no longer steers a turn of
  other standing either: its message waits and runs after it.
  See [Signed requests](docs/remote-access.md#signed-requests).
- **A long shell command no longer stalls the gateway while Auto decides
  whether to ask.** The check for SQL that removes data was one pattern tried
  again from every character of the command: about a second for an 8,000
  character command and many seconds for a longer one, on the event loop. It
  is two searches a line now, and a command over 16,000 characters is asked
  about without being read.
- **A signed request's passwords and keys are bound to its signature.** The
  vault password, private keys and environment value sent beside a signed
  request (`signed.secrets`) were not covered by the signature, so whatever
  relayed the request after you confirmed it could replace them. The signed
  statement now carries `secretsHash`, a SHA-256 over those values and 32
  random bytes the device draws for that request and sends beside the
  statement (`signed.secretsSalt`); the gateway checks it and stores the salt
  nowhere, so the audit row is still no way to test password guesses. Every
  signed request carries it, so a secret can be neither swapped, added nor
  dropped. The CLI, the web console and the desktop app sign it; a client
  from before this change is refused with `device.signature_invalid` and a
  message to update it. `devices.challenge` now names the statement form
  (`statementVersion`), so a client newer than its gateway says to update
  the gateway and signs nothing. The signing sheet and the Touch ID dialog
  say a vault password or environment value is bound to the signature
  (they said it was not part of what is signed).
- **A signed trading request names the paying wallet in the parameter the
  gateway reads.** A send, bridge, revoke, deposit, recurring buy, trigger
  or bracket that a paired browser signed was accepted with a `wallets` key
  and no `wallet`, although those methods read only `wallet`: the gateway
  then picked the primary wallet itself. Now `wallets` is refused on every
  trading write but a swap, a swap's `wallets` must be a list of addresses
  or `"all"` (and not sent beside `wallet`), a signed `trading.unwrap` names
  its wallet by address, two spellings of one term (`chainId` and `chain`,
  `toChainId` and `toChain`, `to` and `recipients`, `token` and
  `target`/`poolId`) are refused, a swap names each wallet once, and a
  bridge carries no `to`. What the web
  console signs is unchanged (#4248).

## [2026.12.5] - 2026-12-05

### Added
- **One permission mode: `ask`, `auto` or `bypass`.** `permissions.mode` is the
  one permission setting, and one table decides every gated tool call. Ask asks
  before every file change and every command; Auto (the default) runs ordinary work and asks about
  commands that cannot be undone
  ([the list](docs/approvals-and-permissions.md#what-auto-asks-about)) and
  secret files; Bypass asks about nothing but moving money. AgentOS's own vault, keys and config are refused in every
  mode. Set it in Settings › Approvals, with `agentos config set
  permissions.mode`, per run with `agentos agent --permissions`, per session
  with `/permissions`, and per job with `agentos cron add --mode`. Older config
  keys, flags and API fields still load. See
  [Approvals and permissions](docs/approvals-and-permissions.md).
- **Auto can let through a command you plainly asked for (opt-in).** In Auto, a
  command that cannot be undone always asks. With `permissions.auto_judge =
  true` (off by default), a small model call reads the message you typed and
  the command, and lets it run when it is exactly what you asked for. Anything
  else asks as before: any failure, a forwarded, voice or merged message, a
  turn another message has followed, and a command with a shell expansion, a
  pipe, a second command or `sudo`.

### Changed
- **Your own turns are no longer confined to the workspace.** A turn you
  started reads files outside the workspace, `apply_patch` may patch outside
  its root, and `.env.example`-style templates are not secrets. Turns you did
  not start (group chats, other senders, API requests, agent connections) keep
  the old limits.
- **`--permissions bypass` now means Bypass.** It used to mean what is now
  `auto`. `AGENTOS_AGENT_PERMISSIONS=bypass` changes the same way.
- **A new scheduled agent job runs at your mode.** An `agent_turn` job you
  create without `--mode` runs at your current mode, never above `auto` (it
  used to get no shell). What it asks about comes to your approval queue.
- **Your own direct message follows the mode, never above `auto`.** By default
  it runs ordinary commands unasked and asks before one that cannot be undone
  or a secret file; `permissions.owner_dm_mode = "on"` asks before every
  file change and command. `bypass` is refused from any chat.
- **The built-in shell warnlist no longer decides what your own turns ask
  about.** The list of commands that cannot be undone replaces it for you, so
  `pip install` runs unasked in Auto and `docker run --rm` is no longer
  mistaken for `rm`. A warnlist you set in `AGENTOS_SAFE_BIN_WARN` still
  applies, and turns you did not start are asked as before.
- **Approve-and-remember for a delete works in Auto without a sandbox.** It used to be
  ignored there, so the same command asked every time.
- **A scheduled job stored with `--elevated` now asks before a command that
  cannot be undone.** That level is Auto now. It used to run `rm`, `git reset
  --hard`, `git push --force` and `sudo` unasked; each now goes to your
  approval queue and waits three minutes. With no answer the command does not
  run and the run carries on without it. To keep such a job running unasked,
  move it to Bypass from the console or CLI: `agentos cron update <id> --mode
  bypass`.
- **`--permissions off` and `restricted` are deprecated, not changed.** They
  still give `agentos agent` no host shell (under the sandbox when it is on)
  and now print a warning. They are not permission modes.
- **A coding harness in a managed worktree follows your permission mode.**
  `[acp] owner_worktree_mode` is now unset by default and then follows the
  `permissions.mode` of the turn itself: under Auto and Bypass the harness
  edits and runs commands without asking, as before; under Ask it runs under
  `[acp] permission_mode`, so each prompt comes to you. The mode is read from
  the turn every time and never written to the config file or the session. A
  value you set always wins, and a config file that already carries
  `owner_worktree_mode = "approve-all"` (a config saved by 2026.12.3 or
  2026.12.4 wrote the default) keeps it: remove the line to follow your
  mode. A harness in the live workspace or an `allowed_cwds` directory keeps
  `[acp] permission_mode` under every mode.

### Removed
- **Plan mode is gone, and nothing replaces it exactly.** The `/plan`
  command, the plan card, the `exit_plan_mode` tool and the `plan.mode.set` /
  `plan.mode.get` RPC methods are removed, along with the `plan` field of the
  `in_flight_run` snapshot. The closest setting is `/permissions ask`, which
  asks before every file change and every command. It is not the read-only,
  research-only mode plan mode was: the agent's other tools (sending a
  message, scheduling a job, memory, HTTP requests, the browser, MCP tools,
  starting a subagent) do not ask because of it and keep their own gates. See
  [What Ask covers](docs/approvals-and-permissions.md#what-ask-covers). An older client calling the removed methods
  gets `METHOD_NOT_FOUND`, `/plan` typed in a chat is ordinary text, and a
  session that was in plan mode is told on its next turn that it no longer
  applies.

### Security
- **The protected files stay off limits while `execute_code` runs.** The
  wallet vault, owner secret, trading ledger, approval queue and AgentOS
  config were refused when a script's source named them; a path the code built
  as it ran (`os.path.join(home, ".agentos", "wallets")`) got past that, which
  mattered most under Bypass. The Python process now starts with an audit hook
  that refuses file operations on those paths, deleting, moving or copying a
  directory that contains them, and a program started with one on its command
  line, in every mode. It is a second check, not a sandbox
  ([Approvals and permissions](docs/approvals-and-permissions.md#permission-modes)).
- **A wrapper no longer hides a command from the protected-path check.**
  `sudo rm -rf ~/.agentos`, `sudo -u root …`, `timeout 5 …`, `nohup …`,
  `xargs …` and `bash -c '…'` are read as the command they run, and `mv -t
  DIR` / `cp -t DIR` are read with the right source and target. On macOS the
  check also ignores letter case (`~/.AGENTOS`). A recursive copy into a
  directory that holds the vault is now refused, and a recursive search with
  no path run from your home directory counts as scanning it.

## [2026.12.4] - 2026-12-04

### Fixed
- **A stopped "Run now" no longer locks a cron job for good.** Cancelling a
  manual run mid-way left its reservation on the job, so every later tick
  skipped it as `busy` and no scheduled run fired again; a later edit could
  also leave the job `pending` with that reservation, which a gateway restart
  did not clear. A cancelled manual run is now recorded as `cancelled` and
  releases the job (it is not counted as a failure), and startup clears any
  reservation still left on a job, whatever its status
  ([#4202](https://github.com/use-agent-os/agent-os/issues/4202)).
- **Run now no longer ties up the app or CLI for the whole run.** A manual
  cron run (Run now, `agentos cron run`) now answers as soon as the run has
  started and keeps going on the gateway, so the app can list runs and start
  others while it runs instead of timing out with `REQUEST_START_TIMEOUT`. The
  run survives the client disconnecting; gateway shutdown and deleting the job
  still stop it ([#4204](https://github.com/use-agent-os/agent-os/issues/4204)).

## [2026.12.3.post1] - 2026-12-03

## [2026.12.3] - 2026-12-03

### Changed
- **The `gateway` tool is not offered to OpenAI-compatible API turns.** An API
  turn, a throwaway turn, a wake, or a subagent it started cannot restart the
  gateway or read configuration with `config_get`, even when
  `[gateway_control] chat_restart = true`. It joins `cron` and `acp` in the API
  authority ceiling, and restored pre-upgrade API saved work regains the
  current API deny set ([#4164](https://github.com/use-agent-os/agent-os/issues/4164), #4185).

## [2026.12.2.post1] - 2026-12-02

### Added
- **Work you start runs without stopping to ask.** A team you start from the
  console (or your own direct message) can now finish "fix a bug and add a test"
  in your project with the default configuration; chains a channel stranger or
  group, an OpenAI-compatible API request, an agent's connection or a scheduled
  job you did not grant started behave exactly as before (#4183):
  - `agentos cron add|update --dev` (RPC `dev: true`, `cron` tool
    `tool_policy: {"dev": true}`): `--elevated`, `--delegation` and `--acp` for
    every installed coding harness (or the ones `--acp` names) in one flag,
    owner-only like each of the three.
  - `cron add`, `cron update` and `cron status` say what an `agent_turn` job
    cannot do with the grants it has (`missingGrants` in `--json` and the RPC
    row, `missing_grants` in the `cron` tool): a job without a shell or with a
    read-only harness still runs and reports success.
  - A child that was refused a tool call reports it: its completion carries
    `blocked_tools`, the parent's summary reads `refused_tools=...` (passed on
    up the chain) and counts such children beside "N/M succeeded", the chat
    notice names the refused tools (without the reasons), and `sessions.children` rows (the console's Session tab)
    carry `blocked_tools`.
  - A harness that worked in a managed worktree ends with `worktree=`,
    `branch`, `changes=` (diff stat and commits), `uncommitted=` and
    `merge_with=git -C <repo> merge <branch>` in its completion (`worktree` in
    the payload). Nothing is merged or removed for you.
  - `[acp] owner_worktree_mode` (default `"approve-all"`, owner-only): see
    Changed.
- **A team you started manages its jobs, its helpers and its harness sessions.**
  A subagent in a chain you started yourself (console, desktop, CLI or your own
  direct message; the root recorded by the gateway at each spawn, as for ACP
  harnesses), at any depth, keeps four tools every other subagent is denied.
  `cron`: it schedules jobs with the grants that root could give (from a console
  chain `delegation`, `elevated: "bypass"` and a coding-harness grant `acp`; from
  a chain your direct message started, that message's own caps), never `"full"`,
  a script, another channel as the destination or a bound session, and no shell
  or harness grant from a subagent that is sandboxed, locked down or without
  `exec_command` / `write_file`. A job records who asked (`requested_by_agent`
  in the tool's `add`, `list` and `get`), runs isolated, and reports to your
  direct message or, for a console chain, to its run history only. A subagent
  reads its agent's jobs and changes, runs, removes or clones only those its
  agent's subagents or a session it started created. `subagents`: it lists,
  steers and stops the sessions it started and the ones they started (rows below
  its own children carry `started_by`); your own turns reach that depth too.
  `agents_list`. `acp`: only the harness sessions its own chain started, under
  the harness-mode rule, without `doctor`. Chains a channel stranger or group, a
  scheduled job, an OpenAI-compatible API request or an agent's connection
  started keep the full deny list, as does every subagent after a restart. See
  [Agents → What a team you started can manage](docs/agents.md#what-a-team-you-started-can-manage)
  and [Scheduling → Jobs a team you started schedules](docs/scheduling.md#jobs-a-team-you-started-schedules)
  (#4181).
- **A scheduled job can drive a coding harness you grant it.** `agentos cron
  add|update --acp <harness ids> [--acp-mode approve-reads|approve-all|deny-all]`
  (`--no-acp` removes it; RPC `acp` / `toolPolicy.acp`, cron tool
  `tool_policy.acp`) lets one `agent_turn` job's run, and its subagents when it
  also delegates, start the named ACP harnesses with
  `sessions_spawn(runtime="acp")`; every other scheduled run is refused as
  before. The harness runs with the job's fixed mode (`ask` is not accepted;
  what the mode does not approve is rejected, not asked), tightened by a
  gateway-wide `deny-all` or a stricter `[acp] agent_permission_modes` entry at
  every turn, must start with `worktree=true` or under `[acp] allowed_cwds`,
  returns its answer inside the run, and is stopped by the job's timeout, a
  cancel or the end of the run; nothing is woken afterwards. The grant is live
  only while the run is and is yours alone: an agent's connection, an unbound
  connection, a channel stranger or group, an OpenAI-compatible API turn and
  the job's own run cannot set or widen it, nor edit a job that has it; your own
  direct message may give one in a mode it could run unattended itself.
  `cron list` shows it in a `Harnesses` column and `--json` as `acp`. See
  [Scheduling → Let a job drive a coding harness](docs/scheduling.md#let-a-job-drive-a-coding-harness)
  (#4168).
- **Subagents and teams you started can use coding harnesses.** A subagent, its
  own subagents and a coordinator's specialists, in a chain you started yourself at
  the console or in your own direct message, may now start an ACP harness under the
  default `[acp] permission_mode = "ask"`: the harness's permission prompts go to your
  approval queue (and to that DM with Approve / Deny buttons), name the agent and
  sessions that asked, and are rejected after `approval_timeout_s`. Who started the
  chain is recorded by the gateway at each spawn, never read from model output.
  Chains a scheduled job, a channel stranger or group, or an OpenAI-compatible API
  request started are refused as before, as are sandboxed and tool-restricted
  requesters. New owner-only `[acp] agent_permission_modes` (per agent id) sets the
  mode of the harnesses one agent spawns; an agent at `approve-all` must spawn with
  `worktree=true` or into `allowed_cwds`. `sessions_spawn(runtime="acp")` takes a
  `permission_mode` that may only be stricter. Every harness turn runs under the
  strictest of its spawn mode and the modes the live config gives its agent and the
  agent that sent it, so removing an entry or a gateway-wide `deny-all` (which now
  overrides every entry) reaches existing sessions on their next turn. A console turn
  sent over a connection the gateway recognizes as an agent's does not count as yours.
  See [ACP → Subagents and teams](docs/acp-agents.md#subagents-and-teams) (#4169).
- **A harness mode that stops the harness asking needs `approve-all`.** A
  `harness_mode` on `sessions_spawn`, `acp set_mode` and `acp set_model
  option=mode|permissions` may only pick a mode AgentOS knows keeps the harness's own
  prompts (Claude Code and Gemini `default` / `plan`, Codex `read-only`) unless the
  session runs under `approve-all`; `bypassPermissions`, `acceptEdits`, `full-access`,
  `yolo` and unknown modes are refused with `ACP_HARNESS_MODE_NOT_ALLOWED`, and a
  session left in one stops at its next turn without `approve-all` (#4169).
- **OpenAI-compatible `GET /v1/models` and `POST /v1/chat/completions` (non-streaming).**
  Off by default: `[gateway.http] chat_completions = true` (restart to apply) lets any
  OpenAI client drive an agent with the gateway token. `model` names an agent
  (`agentos`, `agentos/<agent_id>`), never a provider model; the session is the
  `X-AgentOS-Session-Key` header (only a session this API keeps,
  `agent:<agent_id>:openai-<name>`; never the operator's, a channel, subagent or cron
  session), else an HMAC of the OpenAI `user` keyed with a
  per-gateway secret (kept on the sandbox's sensitive-path floor), else a throwaway
  session deleted when
  the request ends on any path (client disconnect and timeout cancel the turn, a failed
  delete is retried, startup sweeps what a restart left; such a turn writes no memory,
  and its background processes end with the session). A turn started here is never the
  operator's: it runs unattended under its own `api` caller kind, reaches only its own
  session, its subagents and its own background processes, schedules no cron job and
  starts no ACP harness, a host command that needs approval is refused instead of
  waiting, and approvals, setup changes and trades still wait for you. Its subagents
  and a turn that reports back to its session after the request ended are held to the
  same limits. An agent's token,
  its own process (Linux) and any local caller while an agent's shell runs are refused
  with `403`. Bodies are capped at `max_body_bytes` (20 MiB, chunked too) and
  must arrive within `read_timeout_s` (60 s); at most `max_concurrent_completions` (8)
  requests whose body has arrived are in flight at once, and as many bodies may be
  uploading, then `429`; errors use OpenAI's shape with keys and
  local paths removed. With `auth.mode = "none"` the gateway refuses to start the
  endpoints unless it is loopback-only with no `public_origin`. `stream: true` answers
  `400` until streaming lands, as do `n` other than 1, JSON `response_format`, `tools`,
  `tool_choice` / `function_call` and `logprobs`; sampling and length parameters are ignored. See
  [HTTP API → OpenAI-compatible endpoints](docs/http-api.md#openai-compatible-endpoints)
  ([#3700](https://github.com/use-agent-os/agent-os/issues/3700)).
- **Usage per day.** The gateway now records every billed model call with its time,
  session, agent, model, tokens and cost in `~/.agentos/state/usage.db` (chat,
  subagent and scheduled turns and CLI-backed providers alike), written on a
  background thread so a turn never waits on it. The new `usage.daily` RPC sums the
  records per day for a date range in the caller's time zone, with a split by model.
  The web console's Home shows today's tokens and spend from it, and the Usage page's
  7, 14 and 30 day ranges show exact figures and a spend-by-day chart. Usage from
  before the upgrade has no per-call times and is labelled as such, not spread over
  days ([#3868](https://github.com/use-agent-os/agent-os/issues/3868)).
- **`[sandbox] reap_detached` (default `false`): on Linux, stop what a host
  `exec_command` detached with `setsid` when the command ends
  ([#4160](https://github.com/use-agent-os/agent-os/issues/4160)).** The process-group
  kill at command end misses anything that left the group: 50 of 50
  `(setsid sleep 60 &)` children outlive the command. With the setting on, the host
  shell runs under a small wrapper (`agentos/sandbox/subreaper.py`) that makes itself
  the child subreaper, so orphans are re-parented to it, and stops every descendant
  (`SIGTERM`, then `SIGKILL`) when the command ends, times out or is cancelled: 0 of 50
  survive, and the result ends with `[N leftover process(es) stopped at command end …]`.
  The exit code, environment and signal dispositions are the command's own; each host
  command costs about 11 ms more. Off by default, and with it off the host shell runs
  exactly as before, because build servers and services dev tools daemonise on purpose
  (Bazel and Gradle servers, `pg_ctl start`, `redis-server --daemonize yes`, `pm2`,
  `tmux new -d`, `ssh-agent`) are what it stops. Owner-only; see
  [Tools and sandbox](docs/tools-and-sandbox.md#timeouts-and-leftover-processes).

### Changed
- **`agentos config set <key> <value>` writes the config file.** Without
  `--config` it printed an `export AGENTOS_GATEWAY_…` line and changed
  nothing. It now writes the file the gateway loads
  (`AGENTOS_GATEWAY_CONFIG_PATH`, else `agentos.toml` in the current
  directory, else `<state dir>/config.toml`), prints its path, and says whether
  a restart is needed. An owner-only key set while the gateway runs is written
  but held until `agentos config reload`, as with `--config`. A script that
  parsed the `export` line must set the environment variable itself. The
  `ACP_CWD_NOT_ALLOWED` hint and the docs now give the two commands that work
  (`config set acp.allowed_cwds ...`, then `config reload`) (#4186).
- **Defaults that changed for work you start yourself** (#4183). Each applies
  only to a chain the gateway recorded as started by you at the console, the
  desktop app, the CLI or your own direct message, or to a scheduled job you
  granted; nothing changes for other callers:
  - **A subagent runs at its chain's elevation.** Before, every subagent was
    unelevated: its writes outside its own workspace and its warned commands
    (`rm`, `pip install`) failed with "requires human approval, but this run is
    unattended", although the agent you were talking to ran the same commands.
    Now it runs at the elevation of the turn that started the chain, never
    `full` (the sensitive-path block always applies to a subagent), and still
    under any sandbox, workspace lockdown or write-deny globs that turn had.
    With the console's default `bypass` those calls run; with
    `permissions.owner_dm_mode = "on"` a warned command asks you in the
    approval queue and in that DM and waits. The subagent of a job you gave
    `--elevated` runs at the job's elevation while the run lasts. To keep
    subagents unelevated, lower the elevation of the turn that starts them
    (`permissions.default_mode`, `/elevated`).
  - **`apply_patch` reaches your project from a team member.** It accepted
    paths under the caller's own workspace only; in such a chain it also accepts
    the workspace of the agent that started the chain, under the same
    outside-workspace rules as `write_file`.
  - **A team member's harness may take a worktree of your project.**
    `sessions_spawn(runtime="acp", worktree=true)` from a subagent (and from a
    granted job that runs as a team member) may name the workspace of the agent
    that started the chain, or omit `cwd` when its own folder is not a git
    checkout. Without `worktree=true` that path is refused
    (`ACP_WORKTREE_REQUIRED`); other directories still need `[acp] allowed_cwds`.
  - **A harness you started in a managed worktree no longer asks.** It ran
    under `[acp] permission_mode` (`ask`: one approval per edit, 15 minutes each);
    it now runs under the new `[acp] owner_worktree_mode`, `approve-all` by
    default. A gateway-wide `deny-all` and the agent's `agent_permission_modes`
    entry still win, and a harness in the live workspace or an `allowed_cwds`
    directory keeps `permission_mode`. Each turn is judged by its own sender:
    a turn anyone else sends to that session (`sessions.send` from an agent's
    connection, an API request, another chain, a wake, a resumed turn) runs
    under `permission_mode`. Only a worktree the gateway created and recorded
    counts, and it is cut from the directory's own repository: a workspace
    inside a larger checkout is refused (`ACP_WORKTREE_REPO_OUTSIDE`). Set
    `owner_worktree_mode = "ask"` for the old behaviour.
  - **`--acp` without `--acp-mode` means `approve-all`** (was `approve-reads`),
    for `agentos cron add|update`, the `cron.add` / `cron.update` RPC and the
    `cron` tool. The harness starts in a managed worktree or an `allowed_cwds`
    directory either way. Jobs already stored keep the mode they have, also
    when `cron update --acp <ids>` names other harnesses without a mode; a grant
    given from your direct message under `owner_dm_mode = "on"` still defaults
    to `approve-reads`. Pass `--acp-mode approve-reads` for a read-only harness.
  - **Agent files are listed in `.git/info/exclude`** when a workspace is the
    top of a git checkout (`AGENTS.md`, `SOUL.md`, `TOOLS.md`, `IDENTITY.md`,
    `USER.md`, `MEMORY.md`, `HEARTBEAT.md`, `BOOTSTRAP.md`, `memory/`,
    `.agentos/`), written once at workspace setup and at the next gateway start
    for an existing workspace. `git add -A` no longer stages them and `git
    reset --hard` / `git clean` no longer delete them. Tracked files are
    unaffected; delete a line to track that file.
- **`agentos acp run` refuses to run inside an agent session.** From an agent's
  shell, a scheduled job or its script, or another harness (any of
  `AGENTOS_AGENT_TOKEN`, `AGENTOS_SESSION_KEY`, `AGENTOS_AGENT`,
  `AGENTOS_ACP_LEASE` set, or a running gateway among the process's ancestors)
  it exits 1 with `ACP_AGENT_SESSION` and points at
  `sessions_spawn(runtime="acp")` and the job grant: it started the same harness
  with none of the checks the spawn tool applies. Your own terminal is
  unaffected. A scheduled run and its subagents can also no longer send a
  follow-up to a harness session (`sessions_send` to an ACP key) unless the
  job's grant covers it and the run started that session (#4168).
- **An agent's workspace is beside the main workspace, not inside it
  ([#4178](https://github.com/use-agent-os/agent-os/issues/4178)).** An agent with no
  `workspace` of its own used to get `<workspace_dir>/agents/<id>`, which made its files
  part of the main agent's workspace: `main`'s checkpoints and `/rollback`, its searches,
  its `--workspace-strict` read roots and its sandbox mount all covered them, and `main`
  could rewrite another agent's `SOUL.md` or `MEMORY.md` with no approval. The default is
  now `<workspace_dir>-<id>` (`~/.agentos/workspace-<id>`). **Existing installs are moved
  when the gateway starts:** each agent folder is renamed to the new path with everything
  in it, its file checkpoints follow, and the old path stays as a link (where the platform
  allows) so paths in chats, memory, scheduled jobs and harness sessions keep working. The
  desktop app's `trading` agent moves the same way, prompt files and what it learned
  (`USER.md`, `MEMORY.md`, `memory/`) together. Not moved: an agent whose `workspace` is
  set in the config (teams created earlier name `<workspace_dir>/agents/<id>` explicitly),
  a folder under `agents/` that is not an agent's, and anything when the main workspace is
  its own volume (a sibling would be off the volume; that layout keeps
  `<workspace_dir>/agents/<id>`). A move that cannot be done leaves the agent in use
  where it is and logs `agent_workspace_layout.not_moved`. `agents team create` without
  `--workspace-root` now gives each member its default workspace. What changes for you:
  with `--workspace-strict`, `main` no longer reads other agents' workspaces, and a write
  from `main` into one asks for approval like any write outside the workspace.
- **An unattended ACP spawn that would fail on its first edit is refused up front.**
  Under `approve-reads` (as under `ask`) with `non_interactive_permissions = "fail"`, a
  spawn nobody can answer was accepted and then failed on the harness's first edit; it
  is now refused at spawn (`reason: unattended_requester`). That refusal, and the
  harness-side "cannot answer" error, say what makes it work (start it yourself from
  the console or your DM, or set that agent's `acp.agent_permission_modes` entry), that
  the key is the owner's and that `agentos config reload` applies a file edit. The docs
  no longer recommend `approve-reads` for teams (#4169).
- **`agentos cost` reads the per-call history.** `agentos cost`, the `usage.cost`
  RPC (and the breakdown in `GET /api/usage` and the web chat's `/usage cost`) now
  report usage recorded in the new state file `~/.agentos/state/usage.db` since this
  upgrade, one row per session and model, instead of what the running gateway held
  in memory. `--start-date`/`--end-date` are UTC days and work for any range; one
  that matches nothing is an empty report. Lifetime per-session totals are shown
  only until the first call is recorded; the answer's `source` and `recordedSince`
  (and a line under `agentos cost`) say which. An agent's token now reads its own
  agent's usage only, and any other connection the gateway counts as an agent's
  is refused (`usage.operator_required`), including the user's own terminal while
  an agent's shell command runs
  ([#3868](https://github.com/use-agent-os/agent-os/issues/3868)).
- **`agentos --help` starts in about 0.1 s.** The CLI imports a subcommand's module
  only when that subcommand runs, and `agentos.gateway`, `agentos.session` and
  `agentos.channels` load their public names on first use, so reading the gateway
  config no longer builds the gateway app. `agentos --help` and `--version` drop from
  0.96 s / 145 MB to 0.12 s / 38 MB, `agentos sandbox status` from 0.96 s to 0.34 s;
  every help text is unchanged
  ([#4159](https://github.com/use-agent-os/agent-os/issues/4159)).

### Fixed
- **Your console keeps its standing after the team reports back.** When a
  console, desktop or CLI turn of yours delegated to a subagent and ended, the
  wake that resumed the session ran as a bare system turn, so "fix it, then
  schedule a nightly job with `--dev`" failed at the second half
  (`tool_policy.elevated requires an interactive CLI or Web caller`). The wake
  now runs on the route of the turn that delegated, under that turn's ceiling
  and console root, so it can do what that turn could and nothing more. Wakes
  of work a channel sender, an API request, an agent's connection or a
  scheduled run started are unchanged, as is every wake after a gateway
  restart (#4186).
- **`--dev` finds a harness launched through `npx`.** A dev job's harness grant
  left out Claude Code and Codex when their own CLI was installed and only the
  ACP adapter came through `npx` (how the console launches them). They count
  now, unless `[acp] install_missing_adapters = false`; a harness `npx` would
  download whole is still not counted (#4186).
- A completion on a console session is no longer recorded with
  `delivery_status: "failed"` (`ChannelManagerUnavailable`): a Web or CLI turn
  has no channel to deliver to, so it reads `not_applicable` (#4186).
- **A file tool no longer redirects a real path into the active workspace because it
  has a `workspace` folder in it
  ([#4176](https://github.com/use-agent-os/agent-os/issues/4176)).** `read_file`,
  `list_dir`, the search tools, `write_file`, `edit_file`, `apply_patch`, the media
  tools and `publish_artifact` accept `/workspace/...` and a default-home workspace
  path as aliases of the active workspace. The rule only looked at the path's shape,
  so an agent other than `main` (its workspace is not the default one) that asked for
  a file in another workspace was answered from its own: a `FileNotFoundError` for a
  directory that exists, its own listing for the outer workspace, a different file of
  the same relative name, or a write that landed in its own workspace. `exec_command`
  never applied the rule, so `ls` on the same path disagreed. A path under a
  `workspace` directory that exists on the host is now left alone and treated like any
  other absolute path: readable unless `workspace_strict` is on, approval-gated for a
  write outside the workspace, and refused as outside by the tools that only take
  workspace paths. Paths whose `workspace` directory does not exist stay aliases. The
  file browser's `workspace.files.resolve` follows the same rule.
- **A scheduled agent turn gets no shell unless you elevate the job, and the docs
  now say so ([#4170](https://github.com/use-agent-os/agent-os/issues/4170)).** The
  docs, `agentos cron list` and the in-agent `cron` tool said an `agent_turn` job with
  no elevation of its own ran at `permissions.cron_default_mode` (`bypass` by
  default). It never did: the gateway runs every scheduled turn through a path that
  does not apply that setting, so such a job had no `exec_command`, `write_file` or
  `edit_file`. That stays as it is, so no existing job gains a shell. `cron list`'s
  Elevated column (`effectiveElevated` in `cron.list`) and the `cron` tool's `list` /
  `get` now show only the job's own elevation (empty for a plain job). To give a job a
  shell, run `agentos cron update <id> --elevated`. `cron_default_mode` is still
  accepted in config; it elevates no run, and the checks on who may run or edit a
  plain job still count it as that job's elevation, so they are as strict as before.
- **A bubblewrap-sandboxed command no longer inherits the gateway's environment
  ([#4160](https://github.com/use-agent-os/agent-os/issues/4160)).** bwrap was started
  with the gateway's full environment and passes it on, so provider API keys and every
  other variable reached the sandboxed command; `--setenv` only added the allowlist on
  top. bwrap now starts with the allowlist only (`PATH`, `HOME`, `LANG`, `LC_ALL`,
  `TERM`, `SHELL`, `USER`, `LOGNAME`, `HOSTNAME`, `PWD`), plus the proxy and certificate
  settings (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, `ALL_PROXY`, lower-case too,
  `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`) and the
  names a skill loaded in the session declared for passthrough. A command that relied on
  another variable under bubblewrap (`GITHUB_TOKEN`, `GOPATH`, `CARGO_HOME`,
  `RUSTUP_HOME`, `JAVA_HOME`, `NODE_OPTIONS`, `VIRTUAL_ENV`, `TMPDIR`, `XDG_*`, …) no
  longer sees it. Seatbelt already started the command with the plain allowlist.
- **An `execute_code` timeout returns on time and stops what the script started
  ([#4160](https://github.com/use-agent-os/agent-os/issues/4160)).** A timeout killed
  only the interpreter, then waited for its output pipes, which a grandchild still held:
  a 2 s timeout with a 60 s grandchild returned after 60 s, and the grandchild kept
  running. On the host (sandbox off, or the re-run after an approved sandbox denial) the
  interpreter now leads a process group of its own; a timeout or a cancelled call kills
  the group (`SIGTERM`, then `SIGKILL`; `taskkill /T /F` on Windows) and stops reading
  output 0.25 s later. The same case now returns in about 2.1 s with no survivor, and the
  result keeps what the script printed before the timeout. A script that finishes while
  a child it started still holds its output returns with its own exit status about 0.25 s
  after it exits (it used to wait for the child) and says its output may be incomplete.
- **Command output is capped while it is read
  ([#4160](https://github.com/use-agent-os/agent-os/issues/4160)).** `exec_command` on the
  host read the command's whole output back (28 MiB of output came back whole and grew
  the gateway by about 56 MB); `execute_code` and the bubblewrap and seatbelt backends
  read whole pipes and cut afterwards. Each now keeps at most its cap and only counts the
  rest: 1 MiB for host `exec_command` (new; it had none), 1 MiB per stream for the
  backends, about 200 KB per stream for `execute_code` before its 50,000-character cut. Cut
  output ends with `[output truncated: kept the first N bytes, M more not shown]`, also
  where `execute_code` used to cut silently. The same flood now grows the gateway by under
  3 MB. Secrets are masked before the cut, so one that straddles it is masked whole. The host re-run after an approved sandbox denial now goes through the same
  path as host `exec_command`, so it gets the cap, the cancellation cleanup, and no
  longer waits on pipes a leftover process holds.
- **Your chat gets a subagent's result once, also when it ends before its parent yields
  ([#4149](https://github.com/use-agent-os/agent-os/issues/4149)).** A subagent that
  ended while the turn that started it was still running (it failed at once, or the
  parent's model was slow to call `sessions_yield`) sent `Subagent <name> completed …`
  and then the parent answered too. That line now waits for the turn to end and is sent
  only when the turn did not yield to it (and was not stopped or reset). A wake turn that succeeds with no text (and did
  not delegate again, answer with the `message` tool or answer `NO_REPLY`), and a wake
  given up on after 30 minutes, now tell the chat once, in the fixed "could not be
  written" words, instead of nothing. A wake turn's `NO_REPLY` is no longer sent to the
  chat verbatim. Two helpers of one agent are numbered in the line
  (`Subagent Launch Lead #2 …`). `/abort` replies `Turn aborted. Also stopped 2 subagent
  runs started from this chat.` / `Stopped 6 subagent runs started from this chat.`. A
  scheduled run's failure text names the subagents' agents, not their session keys. A
  restart-recovery wake hold that no recovery will settle is sent by the next boot (one
  older than a day, the limit of the other boot sweeps, is closed without a wake), and
  a stopped subagent's report that arrives after its parent's chat was reset stays out
  of the new conversation.
- **GitHub releases carry the wheel and the Windows portable zip again.** Since
  2026.11.30 the Windows release build refused the wheel it had just built: its release
  guard did not know the bundled role templates
  (`agents/role_templates/<role>/AGENTS.md`, `SOUL.md`, `IDENTITY.md`), which a team
  needs at runtime. The GitHub releases 2026.11.30, 2026.12.1 and 2026.12.2 therefore
  have no `use_agent_os-<version>-py3-none-any.whl`, no Windows portable zip and no
  `SHA256SUMS`, so `install.sh`, `install.ps1` and the README's wheel URL fail for
  them; installs from PyPI were not affected. The guard now allows exactly those three
  files per role, and a test checks the real template tree on every pull request.
- **A turn's first finish no longer freezes the gateway while prices load.** The
  savings estimate at the end of a turn could fetch OpenRouter (or OpenCAP/Surplus)
  prices synchronously on the event loop, which held up that turn's `done` and every
  other client for up to 3 s per uncached model, hourly. Price lookups now answer from
  the cache or the static table and refresh on a background thread, one request per
  model or catalog at a time; an expired live price keeps being used, retried every
  5 minutes for as long as its refresh keeps failing. Until the cache is warm, the
  first turn(s) are priced from the static table not only in the savings estimate
  but also in the spend ledger and budget row (when the provider reports no billed
  cost) and in the router's cheapest-tier choice. Gateway boot now contacts the
  public pricing catalogs (openrouter.ai, OpenCAP, Surplus) for the configured
  model and every router tier under any provider, instead of only for OpenRouter,
  even if no turn ever runs, and no longer waits for them. Locally served models (a
  local provider, or a `llm.base_url` on this machine or a private network, judged
  from the URL alone: a loopback, private, link-local or Tailscale `100.64.0.0/10`
  address, a single-label host, or a `.local`, `.internal`, `.lan`, `.home.arpa` or
  `.ts.net` name) and `image_only` tiers are left out of the boot fetch; the first
  turn's price lookup can still send such a model id to openrouter.ai. Set `AGENTOS_OPENROUTER_LIVE_PRICING=0`,
  `AGENTOS_OPENCAP_LIVE_PRICING=0` or `AGENTOS_SURPLUS_LIVE_PRICING=0` to turn these
  fetches off ([#4158](https://github.com/use-agent-os/agent-os/issues/4158)).
- **Copying a plain code block of wrapped prose pastes as flowing paragraphs.** A reply
  that hands over text to paste elsewhere (an email, a message) in an unlabeled, `text`
  or `markdown` block is often hard-wrapped at about 80 columns, and the block's Copy
  button used to keep every one of those breaks. Copy now joins the lines a wrap broke
  and keeps the breaks the author meant (blank lines, list items, headings, quotes,
  short lines), in the desktop app and the web console. Code, tables, aligned columns
  and blocks in a programming language still copy exactly as shown.

### Changed
- **One rule for every CLI confirmation prompt.** `sessions delete`, `agents delete`,
  `agents team create`, `projects delete`, `checkpoints restore`, `env get --reveal`,
  `env unset` and `wallet remove` now behave like `cron run`: off a terminal (a script,
  `echo y | ...`) they exit 2 and name the skip flag instead of reading a piped answer,
  and with `--json` they need that flag (`env get --reveal --json` and `env unset --json`
  used to skip the question, `agents delete --json` and `projects delete --json` used to
  ask; pass the flag. `agents team create --json` still runs without asking). Git Bash and other mintty terminals on
  Windows count as a terminal.

## [2026.12.2] - 2026-12-02

### Security
- **A cron job cloned from a chat or by an agent keeps the source job's denies and
  write-deny globs.** `cron add clone_from=... tool_policy=...` from anything but your
  own console used to replace the source job's policy, so the clone could drop a
  `deny` entry or write-deny glob the source carried; they are now combined, as
  `cron update` already did. `http_request(output_path=...)`, `tts`, `music_generate`,
  `song_generate`, `voice_convert` and `dubbing_download` refuse a write their
  confinement forbids before the request or provider call, so a certain refusal spends
  no API call; `http_request` also refuses an `output_path` that already exists before
  sending. An agent's own gateway connection reading `checkpoints.summary` /
  `checkpoints.diff` of a session it spawned now follows `[session_access]`: under
  `visibility = "self"` it is refused, and a spawned session from before `spawned_by`
  existed counts as spawned there too, so `visibility = "tree"` does not refuse it
  ([#4120](https://github.com/use-agent-os/agent-os/issues/4120),
  [#4081](https://github.com/use-agent-os/agent-os/issues/4081)).
- **An agent's connection can no longer un-pin a cron job's elevation.** A job pinned
  to `elevated: "off"` runs without elevation whatever `cron_default_mode` says.
  Before, an agent's shell (or any connection that proves no owner secret) could
  clear that pin with `cron update` (`"elevated": null`, or a `--tool-policy` without
  `elevated`), and the job then ran at `cron_default_mode` (`bypass` by default).
  Such an update is now refused with `cron.operator_required`, like setting an
  elevation; your own terminal and the app are unchanged
  ([#4123](https://github.com/use-agent-os/agent-os/issues/4123)).
- **Delegated work keeps the sandbox, workspace lockdown and write-deny globs of the turn
  that started it.** The authority ceiling carried to subagents (nested ones included),
  `sessions_send` turns, completion wakes, goal continuations and a scheduled run's
  subagents bounded only tools and elevation, so a sandboxed agent with write-deny globs
  could reach an agent in its `allow_agents` with neither and get an unsandboxed shell and
  unrestricted file writes. The ceiling now carries all three and the stricter side wins:
  the derived turn's commands run under the sandbox (refused, with its file writes, when
  the sandbox is off; no elevation or approval routes around it), lockdown applies if
  either side had it, and the globs are combined. The same checks now cover git,
  `http_request` output, generated images and audio and the skill writers, and a command
  the sandbox denies is never re-run on the host for such work. No turn confined by the
  sandbox, lockdown or write-deny globs (its own or inherited) can start or drive an ACP
  harness, by spawn, `sessions_send` or `subagents steer`; your own console under the
  default `bypass` elevation still can. `apply_patch` now honours workspace lockdown, an
  approval can no longer lift elevation above the ceiling, and a job a chat schedules or
  edits keeps the write-deny globs it already had plus the chat's. Work queued before the
  upgrade keeps its tool and elevation bounds. A malformed stored ceiling fails closed:
  bad tool lists or globs deny every tool, a bad `sandboxed` or `workspace_lockdown`
  reads as on. See
  [`docs/tools-and-sandbox.md`](docs/tools-and-sandbox.md#delegated-work-and-caller-authority)
  ([#4115](https://github.com/use-agent-os/agent-os/issues/4115)).

### Added
- **Desktop: pick the agent and the project of a new chat.** The Chat home has two chips
  under the composer, as the Web UI's new-session page does: **Agent** (who answers,
  with **Manage agents…** into Settings) and **Project** (where the chat is filed).
  Picking a project also switches to that project's agent unless you chose one yourself.
  The chat is filed before its first message is sent, so the first reply already reads
  the project's brief.
- **Desktop: manage agents in Settings.** Settings has a new **Agents** section, the Web
  UI's Agents screen in the app's own style: every agent with its ID, model, tools and
  skills under a summary strip, **New agent** and **Edit** in one sheet (ID, display name,
  description, tools, enabled; workspace and agent directory under **Advanced**),
  **Delete** behind a confirm, **Customize** to start a new agent from the built-in `main`,
  and **Chat** to open a new session with an agent. A new agent is created with everything
  filled in at once; an edit sends only the fields that changed. Connected to a gateway the
  app did not start, the page is read-only and says how to change that.
- **`/permissions` and "Allow for this session" in your own chat.** In your own direct
  message on Telegram, Slack and Discord, `/permissions` (and `/elevated`) now works like
  in the terminal: `bypass`, `on`, `off` (back to `permissions.owner_dm_mode`) and
  `status`, for that chat session only, never `full` and never above
  `permissions.default_mode`. Anywhere else (another sender's DM, a group, a channel) it
  answers with a fixed refusal and changes nothing; before, every chat answered
  "Unsupported command", although the docs told you to type `/elevated` there. A prompt in
  your own DM also gets a third button, **Allow for this session**: it approves the
  command and sets that session to `bypass` (capped the same way), so the rest of the
  session does not ask. Only you can press it, in that chat, on that prompt; a copied or
  edited press on any other prompt is refused. Both live in the gateway's memory for that
  one session and are cleared by `/new`, `/reset` (in the chat, the console or the CLI),
  deleting the session or a restart. On Slack and Discord `/permissions` also works as the
  app's native slash command in your own DM with the bot (not in a DM between you and
  someone else).
  Groups keep Approve / Deny as before. See
  [`docs/approvals-and-permissions.md`](docs/approvals-and-permissions.md#your-own-direct-message)
  ([#4122](https://github.com/use-agent-os/agent-os/issues/4122)).
- **Schedule team jobs from your own direct message, including for another agent.**
  "Every morning at 8:00 the CMO plans content and assigns it to the team", sent from your
  own direct message, now just works: the in-agent `cron` tool accepts
  `tool_policy.delegation` there, and a new optional `agent_id` runs the job as another
  configured agent (validated against `main` and the enabled `[[agents]]`, always in an
  isolated session) and lists, edits, runs or removes that agent's jobs. Results deliver
  back to the direct message the job was created from. Such a job never runs above what
  your direct message may do unattended: it is marked `tool_policy.requester = "owner_dm"`
  and capped again at every run, so with `owner_dm_mode = "on"` it has no elevation (no
  shell; a warned command is refused, never run and never left waiting) and only with
  `"bypass"` may it be elevated to `bypass` (never `full`). Scripts, `delivery.mode =
  "channel"` and grants on console jobs stay console-only, and a turn your direct message
  only queued, woke or spawned, every other chat, and an agent's own turn keep every
  refusal, `agent_id` included. The mark is written by AgentOS only (a
  `tool_policy.requester` from a chat is refused), and your direct message runs a
  console job only when it would not run above that reach. Raising such a job's
  elevation or turning on delegation from your own console (toggle or
  `--tool-policy`) makes it a console job; an edit that grants nothing (a rename, a
  new schedule, a replacement policy that grants no more) keeps the cap, and an
  agent's connection never lifts it. See
  [`docs/scheduling.md`](docs/scheduling.md#schedule-a-team-job-from-your-own-direct-message)
  ([#4123](https://github.com/use-agent-os/agent-os/issues/4123)).
- **A new team's coordinator runs the whole team at once.** `agentos agents team create`
  (preset or `--roles`) and `team.create` from chat set the coordinator's
  `subagents.max_concurrent_children` to its number of specialists (3 for the preset, 5 for a
  CMO with five specialists) instead of the default 2, bounded by the gateway's child-run cap
  (`task_runtime.max_nested_concurrency + max_concurrency - subagents.subagent_reserved_slots`,
  6 by default). When the cap bounds a team, the setup card and the CLI say so and name the
  keys; when the default lane already allows the whole team, nothing is written. Agents that
  existed before are not changed, and Undo removes the setting with the team. The docs now
  name `acp.permission_mode = "approve-reads"` as the low-noise ACP mode for your own team.
  See [`docs/agents.md`](docs/agents.md#the-whole-team-at-once)
  ([#4125](https://github.com/use-agent-os/agent-os/issues/4125)).
- **Your own direct message counts as you.** On Telegram, Slack and Discord, a direct
  message from one sender listed in that channel entry's `setup_approvers` (admitted by the
  channel, a one-to-one chat the platform itself proves — never a Slack multi-person DM, a
  Slack Connect sender from another workspace, a Telegram edit, a Discord group DM, a bot or
  a webhook —, not a merged batch of several senders, not work another turn started) now gets
  your console's trust: a warned command (`rm`, `pip install`, a write outside the
  workspace) asks with **Approve** / **Deny** buttons in that chat instead of failing as
  unattended, `agents_list`, `subagents` and ACP harnesses work there (harness prompts
  arrive as buttons in the chat), and the work it starts counts as started by you, under
  the same ceilings. New `permissions.owner_dm_mode` = `"on"` (default, asks) |
  `"bypass"` (does not ask; also lets your DM's setup requests apply at once) | `"off"`.
  It never runs above `permissions.default_mode` (a session `/elevated` mode does not lift
  it), cron jobs created from the chat keep the chat rules however many `sessions_send` hops
  later, and the chat cannot run, edit or remove a script, elevated or delegating job.
  **If you listed someone in `setup_approvers` only to approve setup
  cards, their direct message now gets this trust too: list only yourself, or set
  `owner_dm_mode = "off"` to keep the old behaviour.** Groups, other senders' DMs, email,
  and queued or woken turns are unchanged; `requiresConsole` proposals still wait for the
  console, and an agent or an unproved console cannot change `setup_approvers` or
  `owner_dm_mode`. See
  [`docs/approvals-and-permissions.md`](docs/approvals-and-permissions.md#your-own-direct-message)
  ([#4121](https://github.com/use-agent-os/agent-os/issues/4121)).
- **Custom agent teams from chat.** `team.create` in `propose_setup` takes `roles`: 2 to 12
  roles, each with an id and optional name, description, persona, instructions, skills, model
  and avatar. The coordinator (the first role, or `coordinator`) may hand work to every other
  one, and the whole team counts as one of a proposal's 10 changes, so a six-role team plus
  its routes fits in one proposal. A new `agent.persona.set` change writes an existing agent's
  `SOUL.md`, `AGENTS.md` and `IDENTITY.md` (avatar included), replacing files already there
  only with `overwrite: true`; changing the files of the requesting agent or of any agent that
  existed before the proposal is approved in the console only, like `agent.set` on itself. A proposal
  that only sets personas writes no config and has no Undo. `agentos agents team create --roles
  roles.toml` does the same from the CLI. Role ids must be safe ids, persona and instructions
  (the coordinator's roster included) are capped at 8 KB each, free text holding a credential
  is refused, and a skill no installed skill has is refused when the proposal is filed. Tools
  and `allow_agents` stay under `agent.set`. Without `roles`, `team.create` writes the same
  preset as before. The setup cards in the console, the desktop app and chat list the roles.
  See [`docs/agents.md`](docs/agents.md#custom-roles)
  ([#4124](https://github.com/use-agent-os/agent-os/issues/4124)).
- **A scheduled job can delegate to subagents.** `agentos cron add --delegation` (off by
  default, `agent_turn` jobs only) lets a cron turn start subagents with `sessions_spawn` and
  wait for them, so a coordinator and its team can run on a schedule, or a job can have an
  independent reviewer check its output before delivery. A scheduled run is one-shot, so in
  a cron turn `sessions_yield` waits for the subagents and returns their results in the same
  turn; the run's session is never woken, including after a restart. The run owns its
  subagents: it collects the ones its turn left running under the job's `--timeout` and
  stops whatever is still running when it ends. A subagent never gets more tools or
  elevation than the job, and another agent still has to be named in
  `subagents.allow_agents`. Without the flag a cron turn still cannot reach
  `sessions_spawn`, whatever its tool policy says. See
  [`docs/scheduling.md`](docs/scheduling.md#delegate-to-subagents)
  ([#4112](https://github.com/use-agent-os/agent-os/issues/4112)).

### Fixed
- **Your chat gets a team's result once, and `/abort` says what it stopped (#4146).**
  When the session behind a chat yielded to its subagents, the chat received a raw
  `Subagent agent:<id>:subagent:<id> completed with status …` line next to the session's
  own answer, and again after `/abort` or a restart. That line is now sent only for a
  subagent its parent did not yield to (typically one started in the background by a turn
  that then ended), and it names the agent instead of showing a session key; a scheduled run sends none. If
  the answering turn fails or times out, the chat is told once in fixed words. `/abort`
  in a chat that is waiting for its team replies `Stopped 6 subagent runs this chat was
  waiting for.` instead of `No turn is currently running.`. A confirmation asked off a
  terminal (`agentos cron run <id>` without `--yes` in a script or an agent's shell)
  exits 2 and names `--yes` instead of waiting forever; this applies to every command
  that asks first (`cron remove`, `channels start`, `trade approve`, …), so piping `y`
  into one no longer answers it. An approved setup card in chat names the agents it
  created (`Created agents (6): cmo, researcher, …`).
- **A team coordinator that you reach through another agent is woken when its team is done,
  and its answer reaches your chat.** When main handed a job to a coordinator that handed it
  on to its specialists, the coordinator was never woken once they finished (only a gateway
  restart did, minutes later), and even then its summary stayed in its own session. The
  coordinator now counts as running until its specialists are in; it is woken once, its wake
  turn runs as the subagent it is (same parent, same limits) and reports its summary to
  main, which wakes and answers you, once. This holds at every level up to the spawn depth
  limit and across a restart between the specialists finishing and the wake. Stopping main
  while the coordinator waits stops the whole team: the specialists are cancelled, the
  coordinator ends as killed, and main does not answer your chat afterwards. A restart while
  the coordinator's turn runs reports it to main once, as abandoned. Main hears from the
  coordinator exactly once whatever happens while it waits: a wake already on its way when
  you stop it is not sent, a coordinator main kills is reported as cancelled at once (not
  "succeeded" at the next restart), and a `subagents steer` or a message typed into its
  session no longer finishes it and loses the team's result. `sessions.abort` lists a
  coordinator it ended while it waited. Scheduled runs and top-level sessions are unchanged
  ([#4133](https://github.com/use-agent-os/agent-os/issues/4133)).
- **A scheduled job run as a team role is that role.** A cron run loaded only `AGENTS.md`,
  `TOOLS.md` and `HEARTBEAT.md`, so a coordinator's persona (`SOUL.md`) and name
  (`IDENTITY.md`) were missing; both now load, within the usual bootstrap budget and after
  those three, so a long persona cannot push the run's instructions out of it, and
  `USER.md`, `BOOTSTRAP.md` and private memory still stay out. Its subagents now run at the
  job agent's own `subagents.max_concurrent_children` rather than `main`'s (the run's session
  key names no agent), so a team's coordinator runs its whole team at once on a schedule.
  The chat approval card for `team.create` shows the coordinator's
  `subagents.max_concurrent_children`; the in-agent `cron add` result names `agent_id` and
  `delegation`; CLI commands dial the `port` of the config the gateway loads
  (`./agentos.toml`, else `config.toml` in the state directory) when neither
  `AGENTOS_GATEWAY_URL` nor `AGENTOS_GATEWAY_CONFIG_PATH` is set, always on this machine
  (that config's `host` is not dialled unless it is loopback); and an unknown key in a
  channel entry is logged (`channels.entry_unknown_keys`) instead of dropped silently
  ([#4135](https://github.com/use-agent-os/agent-os/issues/4135)).
- **Approve / Deny buttons in your own direct message show up while the command waits.**
  The agent waits for the approval inside its reply, but the prompt was only sent once
  the reply had ended, so no buttons appeared until the wait ran out and the command was
  refused; "Allow for this session" could never be pressed. The prompt now goes out as
  soon as the command asks, once, and the same reply carries on after your press; if the
  chat fails to take it, it is sent again a couple of seconds later. A
  press that answers a waiting command no longer also sends "Approve" / "Deny" as a new
  message (a second, redundant reply) on Telegram, Slack or Discord. A press counts only
  in the chat its prompt was sent to (your DM's prompt pressed from a group was
  accepted), and "Allow for this session" on a prompt the gateway no longer has on
  record says "This prompt is no longer active." instead of "Only the gateway owner
  can…" ([#4134](https://github.com/use-agent-os/agent-os/issues/4134)).
- **Approve / Deny buttons reach a chat turn that runs on the gateway's task runtime.** In a
  running gateway every chat turn runs there, and a tool's pending approval in a chat turn
  was only sent as buttons on the in-process turn path, so the prompt never reached the
  chat. It now goes out once the turn ends, once per approval. On Telegram an approval
  prompt no longer goes out with the chat id as its forum topic (`message_thread_id`).
- **Scheduled-job delegation, elevation and scripts are yours alone, on every path.**
  `cron.add` / `cron.update` now refuse a connection bound to an agent (an agent's shell
  running `agentos cron add --delegation`, or one that proves no owner secret) with
  `cron.operator_required` whenever a job would carry delegation, elevation or a script, or
  already carries one and is being changed; plain jobs are unaffected and such a job can
  still be paused. The in-agent `cron` tool now asks whether the turn speaks for the owner,
  not only which session it runs in, so a turn a channel sender queued on a console session
  is not the owner, either for those grants or for aiming a job at a channel. Under a
  delegating run, every subagent collects its own subagents inline and nothing under the
  run is ever woken, after a restart included (an output-schema correction turn too);
  `sessions_spawn(runtime="acp")` is refused there; the run stops its subagents the way an
  abort does (harness turns and pending approvals included; one that fails to stop does
  not keep the others running); a subagent that failed or was
  cancelled fails the run, named; subagent text in the output is marked untrusted and cut
  per child; and a subagent whose session is never marked finished no longer holds the run
  to its timeout ([#4114](https://github.com/use-agent-os/agent-os/issues/4114)).

### Changed
- **Desktop keyboard shortcuts now match the Claude desktop app.** Where the two apps share
  an action they share the key: ⌘B shows or hides the sidebar (was ⇧⌘S), ⇧⌘F opens Files
  (was ⇧⌘E), and new keys ⌘/ (shortcut list), ⇧⌘K (search sessions), ⌘[ / ⌘] (back /
  forward) and ⇧⌘[ / ⇧⌘] (previous / next session in the sidebar). Skills moves from ⇧⌘K to
  ⇧⌘S; Scheduled jobs (⇧⌘J) and the trading desk (⇧⌘T) keep their keys.
- **"You" and "the gateway owner" instead of "operator".** The console, desktop app, chat notices, CLI messages, docs and the text agents read now name the one person who owns the gateway; code names, RPC methods, config keys and `operator.secret` are unchanged ([#4116](https://github.com/use-agent-os/agent-os/issues/4116)).

## [2026.12.1] - 2026-12-01

### Security
- **Only the requester can resolve an exec approval in a group chat.** The Approve / Deny
  prompt for a gated tool run (and a subagent's, relayed to its parent's chat) stays in the
  group, but any admitted member could press it. Now only the person whose message started
  the turn, or a sender in that channel entry's `setup_approvers`, may decide; anyone else is
  refused with a short note and the approval stays pending. The prompt names who can approve.
  With no human requester and no `setup_approvers`, the group prompt has no buttons and
  points to the console. Direct messages are unchanged
  ([#4100](https://github.com/use-agent-os/agent-os/issues/4100)).

### Changed
- **The operator's own setup requests now apply at once.** When you ask an agent in your
  own chat to set up agents, a team, a chat route or session access, `propose_setup`
  applies the change immediately (same validation, revision check, doctor gate, provenance
  and audit as an approval) and the agent tells you what changed, whether a restart is
  needed and how to undo it. Before, every request waited for an approval card and, in
  the web console, an unlock link. The gateway decides this when the request is filed, not
  the agent: the turn must have been started by the operator themself on a proved surface
  (the desktop app, an unlocked console, the CLI, or a direct message from a
  `setup_approvers` sender) and the session must run with unrestricted authority (exec
  without approval, no sandbox, no narrowing tool policy or ceiling). Group chats, other
  agents, queued, wake, goal, cron and subagent turns, unbound connections and restricted
  sessions keep the approval card. A change only the console may decide (an agent's own
  access or routes, wider session access) stays a pending card with one click, unless you
  set `[setup] auto_apply = "all"`, which applies it from a console, desktop or CLI turn
  (never from a chat DM). The gateway itself announces every automatic apply in the
  requesting session and, for a chat DM, in that chat. Elevation `bypass` counts as
  unrestricted, but it keeps the sensitive-path floor a shell cannot cross, so this grants
  something a `bypass` shell cannot do. **Behaviour change:** requests that used to wait for
  you now apply when they qualify; set `[setup] auto_apply = "never"` to keep approval for
  every change. See
  [`docs/agents.md`](docs/agents.md#set-up-agents-from-chat).
- The web console is unlocked **once per browser**, not once per gateway start. The
  proof `agentos console --unlock` (or the pasted operator secret) buys is kept as a
  digest in the gateway database, survives restarts and lasts 30 days after its last use
  (`[setup] console_remember_days`, 1-90), and never more than 90 days after it was
  unlocked; at most 32 are kept, least recently used first. `agentos console --lock-all`
  also works while the gateway is stopped. A remembered browser's storage can be read by any
  process running as the same OS user; see [`docs/web-ui.md`](docs/web-ui.md#remembered-browsers).

### Fixed
- **Security: a turn merged from several messages no longer carries one sender's operator
  origin.** A chat debounce window that merged text from more than one sender, and a
  `collect`-mode message joining a pending turn with a different origin, could have run
  someone else's words as the operator's own request. Both now refuse to merge or mark.
- **Security: the authority ceiling a queued turn runs under.** The `current_tool_context`
  variable of the sending tool call was inherited by turns another turn queued
  (`sessions_send`, subagent spawn, wake), which tool dispatch prefers over the turn's own
  context: the queued turn ran with the sender's authority and origin instead of the ceiling
  it was queued with. It no longer inherits it.
- **Security: an agent can no longer block the operator's Undo.** An agent undoes only the
  proposals it requested, and the operator's Undo replaces a pending agent undo.
- A message from another sender sent in `steer` mode into the operator's running turn now
  queues behind it instead of interrupting it.
- `[setup]` is refused to a connection that has not proved the operator, as it already was
  to an agent.
- The legacy `/api/v1/artifacts` and `/api/v1/attachments` downloads now carry the same
  `Content-Security-Policy: default-src 'none'; sandbox` and `nosniff` as download tickets.
- The link `agentos console --unlock` prints now opens the Inbox (`/control/inbox#unlock=...`).
  It used to open the console root, which redirects to the chat and dropped the
  `#unlock=<nonce>` fragment before the console could redeem it, so the link did nothing.

### Added
- **Undo for applied setup changes.** `setup.proposals.revert` (operator only) applies the
  inverse of an applied proposal and records it as a proposal of its own, linked to the
  original; the agent can ask for the same with `propose_setup(undo=<proposal id>)` and
  it follows the same auto-apply rules. It is refused, naming the paths
  (`setup.revert_conflict`), when the config changed since in a way it would overwrite.
  Undoing a team removes the agents it created and keeps their workspace folders.
  Migration V021 adds `kind`, `revert_of` and `reverted_by` to `setup_proposals`.
- **Applied card with Undo** in the web console and the desktop app: what changed, a
  restart action when one is needed, **Undo**, and the state after it.
- **Remembered browsers.** Settings › Approvals lists them (this one marked, last used,
  remembered until) with **Forget**; `operator.session.list|forget|remember`;
  `agentos console --lock-all` forgets all. Migration V022 adds `operator_proofs`. An
  agent's connection can neither present, list nor forget a proof.
- `[setup]` config section (`auto_apply = "operator" | "all" | "never"`, `console_remember_days`),
  operator-only.
- An anonymous, opt-in activation ping, **off by default** (`[observability]
  activation_ping`, `AGENTOS_OBSERVABILITY_ACTIVATION_PING=1`). When on, it sends
  `first_job_delivered` once per install and `active_week` at most once per week,
  with only `event`, `os` and `v`. `DO_NOT_TRACK=1` always wins; it is operator-only
  so an agent cannot turn it on. Exactly what is and is not sent:
  [`docs/telemetry.md`](docs/telemetry.md).
- Setup approval cards in the web console and the desktop app. A setup proposal an
  agent filed shows as a card in the chat that asked, in the Inbox (web) and in
  Needs you (desktop): the agent's summary as untrusted plain text, risk notes,
  typed operations, agents (with avatars) and channels affected, the exact diff, a
  countdown, **Approve** / **Deny** / **Edit** (agents), and the result (applied,
  restart required with a safe **Restart now**, denied, failed, expired, out of
  date with **Ask the agent to propose again**). See
  [`docs/agents.md`](docs/agents.md#the-approval-card).
- The web console can prove it is the operator. **Unlock approvals** (one bar per
  page) takes the operator secret (`<state>/wallets/operator.secret`), sent in the
  WebSocket handshake only to the console's own loopback or `wss` gateway, or a
  single-use link: `agentos console --unlock` asks the running gateway for a
  120-second nonce (`operator.unlock.mint`), the link carries only `#unlock=<nonce>`
  and never the secret, and the console redeems it over its own connection
  (`operator.unlock.redeem`) for a per-tab session proof the gateway mints (digest in
  memory, ended by a restart or `operator.session.revoke`). `hello-ok.auth.operator`
  reports `{proved, via, presented}`.
- `agentos console` prints (`--open`: opens) the web console link.
- Setup cards show "Approve here: chat channels can't approve this" for
  `requiresConsole` requests, "Approved by <sender> on <channel>" for chat deciders,
  `setup.console_required`, and **Approve from email** (a one-time code from
  `setup.proposals.code`, shown once; `setup.approvers.list` names the channels and
  approvers). Web and desktop.
- Approve setup proposals from chat. A channel entry takes `setup_approvers`, a
  list of platform user ids (empty by default: off). When an agent files a setup
  proposal, each approver gets a card in their **direct message** on Telegram
  (inline keyboard), Slack (Block Kit buttons) or Discord (components): fixed
  wording, the proposal id, the changes, the risk notes, the expiry, and the
  agent's summary last as quoted plain text that renders no markup, link or
  mention. Approve and Deny are accepted only from an approver the channel
  admits, in a DM, once, before the proposal expires and only for the content
  hash on the card; a free-text "yes" never approves. After a decision on any
  surface the cards are rewritten as approved, denied or expired. Channels
  without buttons (email) approve with `/approve-setup <id> <code>` and a
  one-time code that only the console shows (`setup.proposals.code` RPC; hashed,
  single use, 10 minutes, five tries). `agentos doctor` checks the approvers
  (`channel.<name>.setup_approver_not_admitted`, `…_invalid_id`,
  `…setup_approvers_no_buttons`, `…setup_approvers_unsupported`).
  `setup_approvers` is operator-only: an agent's config write cannot change it.
  A card never cuts text: when a proposal would not fit a platform's limit it has
  no buttons and says to open the console. A proposal that widens `session_access`,
  or where the requesting agent changes its own definition, routes or delegation
  list (`requiresConsole`), can only be decided in the console. The one-time code
  is for email only and is bound to one approver; any message that mentions the
  command (in any letter case) is answered before an agent turn and never stored,
  and a live code typed into any other message voids the channel's codes. Existing
  databases gain `setup_proposals.requires_console` through migration V020.
  See [`docs/channels.md`](docs/channels.md#approve-setup-proposals-from-chat).
- The bundled `agentos` skill teaches agents to turn "set up a research team and
  route my work group to it" into one `propose_setup` call, with six worked
  examples, and to tell the user where to approve it.

### Changed
- `config.set`, `config.patch`, `config.apply` and the `agents.*` / `agents.bindings.*`
  RPCs now refuse writes to `agents`, `agents_defaults`, `bindings`, `session_access`
  and a channel's `agent_id` and `setup_approvers` from an **unbound** connection too,
  so a setup proposal cannot be walked around. `agents.files.set` refuses any agent
  binding (an unbound console included) writing another agent's files. A console
  that has not unlocked approvals reads them and shows "Unlock approvals to edit
  agents" (also when creating an agent from the new-session dialog); an unlocked
  console, the desktop app and the CLI write as before. The desktop app's Trading
  Desk skips writing its agent on a gateway the app did not start.

### Fixed
- `docs/cli.md` said exec approval prompts on chat channels are sent only to
  direct messages. They go to the chat the turn came from, a group included.
  The text now says so; limiting them to DMs is tracked in #4100.

## [2026.11.30] - 2026-11-30

### Added
- Agents propose setup changes from chat. The `propose_setup` tool files one
  proposal of typed changes (`agent.create`, `team.create`, `binding.add`,
  `binding.remove`, `agent.set`, `session_access.set`). Nothing is written until
  the operator approves it through the `setup.proposals.list|get|approve|deny`
  RPCs (approve takes the proposal's content hash; agent connections are
  refused). Approval runs through the agent registry with
  `created_via = "agent_proposal"`, `created_by` = the requesting agent, a
  structured log entry and a notice in the requesting chat. Proposals expire
  after 30 minutes; an agent holds at most five pending. See
  [`docs/agents.md`](docs/agents.md#set-up-agents-from-chat).
- Docs: `docs/architecture.md`, an overview of the multi-agent architecture
  with four diagrams (routing through `[[bindings]]`, the agent team's
  delegation edges, the subagent lifecycle with the Session panel, and the
  order of the `[session_access]` checks), each with a Mermaid source next to
  it.
- **Subagent sessions nest under their session in the sidebar.** In the
  desktop app a session that spawned subagents is one row with a chevron, the
  number of sessions under it and a light while any of them runs; opened, its
  subagents (and theirs) are rows beneath it, in the order they were spawned
  (the Session tab's order). Closed by default and remembered across a
  relaunch; opening a subagent's conversation opens the rows above it, and a
  search or a filter shows a match under its session. Right and Left Arrow
  open, close and step between a session and its subagents. In both the
  desktop app and the web console a subagent's row now shows its avatar (the
  Session tab's), its label instead of the raw key and its state as a shape
  and in words, also when it is drawn away from its parent (pinned, filed in
  another project, parent not loaded); the web console also opens the parents
  of the open session, keeps a filter's matches under their parent and lists
  nested rows in spawn order instead of newest first. On the desktop a
  subagent's row has no age column (the age is in its tooltip), an unread
  subagent keeps its dot and tints its closed session's count, and archiving
  a session hides its subagents with it: they are not rows and are not found
  by a search until archived sessions are shown. Counts are of the rows a
  list has loaded (200 on the desktop, 500 in the web console) and can be
  lower than the Session tab's. Sessions without a parent link stay as they
  were. The nesting rule is shared (`frontend/src/lib/session-tree.ts`). See
  `docs/desktop-app.md#subagents-under-their-session`. (#4087)

- **Desktop app: a Session tab in the workspace panel.** Next to Files and
  Browser (⌘\ opens the panel): the conversation's workspace changes
  ("Changes +N −M", opening the changed files and a highlighted per-file
  diff) and its subagents, each with the same avatar the web console shows
  for it (also on the transcript's card for a finished subagent), a status
  badge, the label and a live duration; a row opens the subagent's
  conversation. A conversation not sent yet shows no subagents at once, in
  the web console too (it used to wait behind two retries). An older gateway lists the subagents from the
  recent conversations and has no Changes. The Session panel's logic and
  data hooks now live in `frontend/src/lib/session-panel/` and are shared by
  both apps. See `docs/desktop-app.md#session`. (#4085)

- **Web console: a Session tab in the workspace panel.** Its Environment group
  shows the session's workspace changes ("Changes +N −M" since its first
  checkpoint) and opens the changed files with a highlighted per-file diff
  (binary files, cut diffs and sessions without checkpoints say so); its
  Subagents group lists the runs the session spawned, each with its own
  avatar (drawn from the child's session key alone: the same on every load,
  in the list and on the transcript's card, whatever the other subagents are),
  a status badge, the label and a live duration, and each opening the child's
  session. It updates from
  the children's `sessions.changed` events, with the poll as a fallback; an
  older gateway lists the subagents from the session list and hides Changes.
  The transcript's subagent card links to the child session, and the command
  palette gains Open Session. See `docs/web-ui.md#session-tab`. (#4077)

- **Agent team preset, role templates and delegation mode.** `agentos agents
  team create [--prefix P] [--coordinator ID] [--workspace-root DIR]
  [--non-interactive] [--json]` adds a coordinator, researcher, writer and
  reviewer in one config write, each with its own workspace and a short role
  contract in `AGENTS.md` (plus `SOUL.md` and `IDENTITY.md`) that requires human
  approval before external sends, publication, purchases, deletion or
  production changes. The coordinator gets `allow_agents` for the three
  specialists and `delegation_mode = "prefer"`; the specialists get
  `allow_agents = []` and return artifacts to the coordinator. All ids are
  checked first and a failed run leaves nothing behind. `agents add <id> --role
  <role>` seeds one bundled role without overwriting existing files.
  `subagents.delegation_mode` (`prefer` | `suggest` | `off`, per agent or in
  `[agents_defaults.subagents]`) adds a `## Delegation` section naming the
  allowed target agents to the agent's system prompt; unset leaves the prompt
  unchanged, and it never changes tool policy. Agent entries record
  `created_via` / `created_by`, `agents list --tree` groups the team, and
  `agents.create` / `agents.update` accept `subagents`. `agents_defaults` is now
  operator-only for an agent's connection as a whole root (every field under it,
  not only `subagents`), and `agents add`, `agents delete`, `agents bind`,
  `agents unbind` and `agents team create` refuse to run inside an agent's own
  session (`agents list` and `agents bindings` stay available). `agents add`
  now records `created_via = "operator"` on new entries. The delegation block
  lists only agents defined in `[[agents]]`, so it never names the built-in
  `main` even where `allow_agents` lets `sessions_spawn` reach it.
- **Gateway RPCs for a session's subagents and workspace changes.**
  `sessions.children {key, limit?, offset?}` lists the runs one session spawned
  in spawn order (paged, at most 500 per call, not limited by the
  `sessions.list` page): key, agent, a short label (session name or the first
  line of the task, 80 characters; never the task prompt), `status`
  (`queued`/`running`/`done`/`failed`/`cancelled`), `started_at`/`ended_at`,
  model and token usage. `checkpoints.summary {key}` returns lines added and
  removed and the changed files (status, per-file counts; binary files without
  counts) since the session's first checkpoint, computed off the event loop and
  cached for 10 s; `checkpoints.diff {key, path?}` returns a unified diff,
  capped at 256 KiB by default with a `truncated` flag. A child's
  `sessions.changed` event now carries `parent_session_key`. Control surface
  only; an agent's connection reads only its own session (and, for
  `checkpoints.*`, the sessions it spawned). New index on
  `sessions(spawned_by, created_at)` (migration V018). Rows also carry
  `agent_name` and `duration_ms`; file entries `root_label`, `display_path` and
  `lossy_path`; the summary `partial`; a capped diff `total_bytes`. See
  `docs/http-api.md#session-children-and-workspace-changes`. (#4076)
- **Agent routing bindings.** Top-level `[[bindings]]` rules route inbound
  channel messages to an agent by `channel` (entry type), `account` (entry
  name; omitted = every entry of that type), `peer_kind` + `peer_id`,
  `guild_id` (Discord) and `team_id` (Slack), so one bot or workspace can
  serve several agents. The most specific rule wins (peer, peer kind, guild,
  team, account, channel), config order breaks ties, and the channel entry's
  `agent_id` stays the fallback: with no bindings, routing and session keys
  are unchanged. Manage them with `agentos agents bind | unbind | bindings`,
  `agents list --bindings` and `agents add --bind`, or the operator-only RPCs
  `agents.bindings.list|add|remove`. `agentos doctor` reports bindings to
  unknown or disabled agents (`agents.binding.unknown_agent`,
  `agents.binding.disabled_agent`, also for a channel entry's `agent_id`),
  bindings that match no channel entry, unreachable rules, and channels that
  still answer as `main` while other agents exist. Bindings apply after a
  gateway restart; a chat moved to another agent starts a new session. A
  binding to an unknown or disabled agent falls back to the channel entry's
  `agent_id`, and `agents bind` refuses an unknown agent unless `--force`.
  See `docs/agents.md#routing`.
- **An agent can no longer change a channel entry's `agent_id`.** A config
  write (`config.set` / `config.patch`) from a connection the gateway
  recognizes as an agent's is refused when it changes `agent_id` on a
  `[[channels.channels]]` entry, or gives a new entry one other than `main`:
  that would route the whole account to the agent. Your console, desktop app
  and CLI still can.
- **Agent-to-agent access policy and session visibility.** New
  `[session_access]`: `visibility` (`all` default, `agent`, `tree`, `self`)
  limits which sessions an agent's session tools reach (`sessions_send`,
  `sessions_list`, `sessions_history`, `sessions_yield`, `session_pin`,
  `session_search`, `acp`, and `cron` jobs bound to a named session); `agent_to_agent = false` refuses cross-agent
  spawn, send and reads; `allow_pairs = [[from, to], ...]` (`*` wildcard) lists
  the agent pairs allowed to reach each other, checked together with
  `subagents.allow_agents`. The operator's CLI and web console are exempt (a
  turn another caller queued on a console session is not), a session's own
  children stay reachable, and the defaults keep today's behavior. See `docs/sessions.md#session-access`.
- **Per-agent skills allowlist.** An `[[agents]]` entry's `skills` list
  (default: every skill; `[]` = none) narrows the skills injected into that
  agent's prompt and shown by `skill_list` / `skill_view`, and `skill_edit` /
  `skill_delete` refuse skills outside it; `always` skills are not exempt and
  a disabled entry's list still applies. Set it with `agentos agents add <id> --skills a,b` or the
  `skills` field of `agents.create` / `agents.update`. `agentos doctor` reports
  unknown agents in `allow_pairs`, allowlisted skills that are not installed,
  and lists that leave out the bundled `agentos` skill. See `docs/agents.md#per-agent-skills`.
- **Background learning review and skill curator.** Every 10 user turns (or 15
  tool calls) a background auxiliary-model call (task `learning_review`) reads a
  bounded, redacted digest of the conversation with the saved memory and skill
  list and proposes memory saves, new skills and skill patches as strict JSON.
  `[learning] mode` is `propose` (default: drafts only, listed by
  `agentos skills learned` and applied with `apply`), `auto` or `off`; every
  applied change keeps the previous version and `undo` restores it. A daily,
  idle-only curator archives workspace skills unused for `stale_days` (30) to
  `<state>/skills-archive` — never bundled, pinned or cron-referenced skills —
  with `agentos skills stale | archive | restore | pin`. New `[learning]` and
  `[learning.curator]` config; see `docs/features/skills.md#learned-skills-and-the-curator`.
- `sessions_spawn` accepts an optional **`output_schema`** (JSON Schema). The
  child is told to finish with matching JSON; the answer is validated when the
  child completes, an invalid one gets one automatic correction turn with the
  validation errors, and the completion, `subagents` list and `sessions_history`
  report `schema_valid`, `structured_result` and `schema_errors`. The schema
  (8,000 characters, local `$ref` only) and the result (12,000 characters) are
  size-capped. `jsonschema` is now a direct dependency. See
  `docs/sessions.md#structured-subagent-results`. (#4057)
- **Session goals (`/goal`)**: `/goal <objective>` gives a session a persistent
  goal that the agent keeps working on. After each completed turn a small judge
  model (auxiliary task `goal_judge`, no tools) reads the goal and a bounded
  slice of the transcript and answers `done`, `continue` or `blocked`;
  `continue` queues an internal turn through the normal task queue (a message
  you send meanwhile runs first), `blocked` asks you. `/goal` shows the goal,
  `/goal pause|resume|clear` control it, `--max-turns N` (default 20) and
  `--budget-tokens N` bound it, and repeated failures back off and then pause
  it. Goals are stored with the session and come back paused after a gateway
  restart unless `[goals] resume_after_restart` is on. Available in
  `agentos chat` (gateway mode) and on chat channels; the agent gets a deferred
  `goal` tool (`get`/`set`/`update`/`complete`). New `[goals]` config section,
  `goal.command` / `goal.get` RPC methods and a `session_goals` table
  (migration `V017`). See `docs/sessions.md#session-goals`. (#4058)
- **File checkpoints and rollback.** Before the first file-changing tool call of
  a turn (`write_file`, `edit_file`, `apply_patch`, or an `exec_command` /
  `background_process` that matches `rm`, `mv`, `sed -i`, `truncate`, `>`
  redirection, `git checkout|reset|clean`, ...), AgentOS snapshots the
  workspace into a shadow git store under the state directory; your own `.git`
  is never touched, `.gitignore`, `node_modules`, `.venv` and large files are
  left out, and a snapshot error never fails the tool call. `/rollback` in the
  terminal chat and channels lists, diffs and (with `--yes`, terminal chat
  only) restores them, and `agentos checkpoints list|diff|restore|prune` does
  the same from a shell. A restore first checkpoints the current state, so it
  can be undone. New `[checkpoints]` config section (`enabled`, `max_files`,
  `max_total_mb`, `max_file_mb`, `retention_days`, `max_per_workspace`,
  `timeout_seconds`); on by default. See `docs/tools-and-sandbox.md`.
- Providers **`claude_cli`** and **`codex_cli`**: run AgentOS turns on the
  Claude Code or Codex CLI you are logged in to, so a turn is covered by your
  Claude or ChatGPT subscription instead of an API key
  (`agentos configure provider --provider claude_cli --model sonnet`). The CLI
  is the model of the AgentOS agent, not a separate coding agent: it gets the
  AgentOS system prompt and tools, and each tool call it makes is run by the
  AgentOS engine, with the usual tool policy, approvals, hooks and transcript,
  then answered to the same running CLI process. The CLI's own tools are off
  (Claude Code) or fenced in a read-only sandbox with approvals refused
  (Codex), it loads none of your CLI settings, and follow-up turns resume the
  CLI's session instead of resending the conversation. AgentOS never reads or
  stores the CLI's credentials, and removes API-key variables from its
  environment unless `[cli_providers.<id>] allow_api_key_env` is set.
  `agentos doctor` and `agentos providers status` report a missing binary or
  login. New `[cli_providers]` config section; see
  `docs/providers-and-models.md#subscription-cli-providers`. (#4053)
- Desktop: a **workspace panel** with two tabs, **Files** and **Browser**. In
  Chat mode it sits to the right of the conversation and the chat stays
  usable beside it: drag, click or use the arrow keys on the edge between
  them to size it (340 to 760 px). Where there is no room for both, at the
  trading desk, on pages without a chat, or when you expand it, it is shown
  as a sheet over the window, without losing the open file or the scroll
  position. Opened from a button at the end of the chat's session actions,
  from **Files** and **Browser** in the sidebar, and with ⌘\ (the panel),
  ⌘⇧E (Files) and ⌘⇧B (Browser); open state, tab and width are kept across
  restarts.
- Desktop Browser tab: the agent's browser for the conversation on screen, as
  a picture refreshed while you look at it, with its tabs, an address field,
  back, forward and reload, and a start button. View and navigate only:
  clicks and typing on the page stay with the agent. A browser that is off,
  not installed, waiting for attach consent or not running says what to do
  next. Needs a gateway from 2026.11.27 on.
- Desktop: finished tool rows that read or wrote workspace files carry
  **Open in Files** with one chip per file, on a line under the row that
  shows while the row is closed, and the last browser row of a reply carries
  **Open in Browser**. A path outside the workspace, or a hidden one, says
  so instead.
- Desktop: Files and Browser say when the app has lost its connection to the
  gateway, and come back by themselves when it returns.

### Changed
- CI: pull requests type-check, lint and test the desktop app. A `desktop` job
  in `.github/workflows/ci.yml` runs `npm --prefix desktop run check` on Ubuntu
  (`npm ci --force --ignore-scripts`, because the app declares macOS only)
  when `desktop/**`, the console source the desktop imports through `@/`, or
  the console's npm manifests change; `CI result` fails when it fails. The
  app is still packaged and signed only by the macOS release workflow.
- **Wake and continuation turns run under the ceiling of the turn behind
  them.** A subagent-completion wake, a background-command completion wake and
  a goal continuation turn now run under the authority ceiling of the turn
  that caused them, and `collect` queue mode no longer merges turns that carry
  different ceilings. Only turns whose origin already carried a ceiling are
  affected: spawned children (every one carries its spawner's, an operator's
  included, so its own wakes now take it) and turns queued by `sessions_send`
  or steer. Plain channel, web and cron turns carry no ceiling and are
  unchanged. If the origin task row is gone the lookup finds no ceiling, as
  before.
- Desktop Files moved from a dialog over the window into the workspace
  panel, beside the chat. It now shows the workspace of the session's agent
  (it always showed `main`'s), refreshes by itself when the agent writes a
  file, and offers Download.
- Desktop: opening Scheduled jobs, Skills or Settings closes the workspace
  panel only while it is a sheet; beside the chat it stays open.
- Desktop: a dialog that closes after the control that opened it is gone
  hands the keyboard to the composer instead of leaving it nowhere, and Tab
  can no longer leave a dialog from an element reached with the arrow keys.
- Web console Browser tab: a hidden tab no longer asks the gateway for the
  browser's status, a browser that becomes unavailable while a page is
  showing is noticed (the tab reads the status again when a picture fails,
  and slows down while pictures keep failing), and a request still running
  when you switch session keeps its busy state and its error with the
  session it belongs to.
- Web console Files tab: a folder the gateway refuses no longer stays listed
  under a filter.
- Trading automation no longer asks about size on every run. The buys of a
  DCA mandate and the fires of a price trigger or bracket skip the per-order
  approval threshold (`trading.approval_threshold_usd`): you approved the
  automation with its size, and only you can change it. The threshold still
  judges every order the agent places in a chat turn or a mission. The daily
  cap, the price-impact ceiling and the unpriced-order rule still apply to
  automated orders, so one can still wait for you for those reasons. The
  "each buy waits for you" warnings and stamps are gone
  (`guards.buysNeedApproval` and `action.needsApproval` are now always
  `false`).

### Fixed
- Registry writes to agents, bindings and session access now record a pending
  restart reason. Before, a route or agent change made through the registry
  was saved without noting that a restart was needed, so the config RPCs and
  `agentos doctor` did not report it. The registry batches several writes into
  one config write that is rolled back as a whole. The agents root is covered
  too: the gateway's `agents.create`, `agents.update` and `agents.delete` RPCs,
  the binding RPCs and an approved setup proposal now leave a pending restart,
  until the gateway restarts; `agentos doctor` reports it as
  `gateway.config.restart_pending` with `agents` among its reasons, and the
  config RPCs report `restartRequired`. Scripts that read doctor's output may
  see one new warning after such a write. `agentos agents add` and
  `agents delete` behave as before: the CLI writes the config file itself, so
  it does not mark the running gateway. No command or flag changed.

## [2026.11.28] - 2026-11-28

### Security
- Trading vault, auto unlock under the macOS desktop app: the key that opens
  the stored vault password (`unlock.key`) is no longer a file in your home
  directory. The app keeps it in the macOS keychain and hands it to the
  gateway it starts over a pipe the gateway reads once at boot
  (`AGENTOS_VAULT_KEK_FD`); the gateway seals the password under it and
  deletes the key file it used before. Reading every file you own no longer
  recovers the vault password. An existing vault moves over on the first
  start after the update, with nothing to do. What does not change: a
  process running as you that rewrites AgentOS's own installed files can
  still reach the key at the next start; the OS sandbox and `manual` unlock
  remain the boundaries against that.
- A vault moved onto the app's key does not unlock by itself in a gateway
  started without the app (`agentos gateway run`): unlock there with
  `agentos wallet unlock`. Such a gateway never seals the password back under
  a key on disk. `agentos wallet mode auto`, run there, still does, as an
  explicit request.
- Desktop: the packaged app disables Electron's `ELECTRON_RUN_AS_NODE`,
  `NODE_OPTIONS` and `--inspect` entry points, which would let another
  process run its own code as the signed app, and no longer passes
  `PYTHONPATH`, `PYTHONSTARTUP`, `DYLD_INSERT_LIBRARIES` and similar
  variables from its launch environment into the gateway.

## [2026.11.27.post1] - 2026-11-27

### Changed
- Desktop Trading: a DCA mandate the agent proposes in chat is approved in
  one place only, the approvals area above the composer. The chat card no
  longer repeats **Approve & start** / **Reject**; it shows the plan and a
  line pointing to the approvals area (trading agent prompt v30).

### Fixed
- Web UI: chat cards (DCA, LP, markets, trigger, chart, cards, flow) said
  "Couldn't load this card: HTTP 404", with or without auth, for saved and
  live turns alike. They asked for the artifact's bare download URL, which
  names no session. Cards, their **Refresh**, image previews, artifact
  downloads and artifact tabs in the workspace panel now load the file
  through a ticket from `artifacts.download`, as the rest of the console
  does. An artifact tab shows an image, Markdown, plain text or an HTML page
  (sandboxed) and offers any other file, a PDF included, as a download.
- Gateway: a published artifact streamed as `session.event.artifact_ref`
  instead of `session.event.artifact`, the name clients, the live-turn
  snapshot and the text-segment boundary listen for.

## [2026.11.27] - 2026-11-27

### Added
- Web UI: the chat's side panel is now a tabbed **workspace panel**. The
  panel toggle in the chat header (or `Mod+\`, or the command palette)
  shows or hides it; its **+** menu opens **Files** and **Browser** beside
  the existing tool-output, artifact and reasoning tabs. Tabs reorder by
  drag (or `Ctrl+Shift+←/→`), close with their × (or Delete) and switch
  with the arrow keys. The panel docks right or bottom, expands over the
  chat, resizes by pointer or arrow keys in either reading direction, takes
  the chat's place when the pane is too small to share it, and is a
  full-screen sheet on phones. Each session remembers its own layout in the
  browser; a session without one starts closed.
- Web UI: **Files** browses the session agent's workspace read-only: a tree
  that loads folders as they open, a name filter, breadcrumbs, source with
  line numbers and syntax colours, rendered Markdown (relative links open
  in Files), images, and clear notices for binary, cut-off (past 1 MB),
  empty and refused files, with Copy path and Download. Tool rows that read
  or wrote a workspace file offer **Open in Files**.
- Web UI: **Browser** shows the browser the session's agent drives: a page
  image refreshed every two seconds while on screen (Fit or 100%), its
  tabs, an address bar, Back, Forward, Reload and Open in your browser, and
  says when the browser tool is off, not installed, waiting for attach
  consent or not started (with **Start browser**). Clicks and typing on the
  page are not forwarded.
- Gateway: `browser.status`, `browser.snapshot`, `browser.start`,
  `browser.navigate`, `browser.history` and `browser.tabs.select` back the
  Browser tab. They are Control-surface methods, refused to an agent's
  connection, and apply the browser tool's own policy: navigation goes
  through its allowlist and private-network check, a page that ends on a
  private address after redirects is left for `about:blank`, and a page on
  one is not captured (relaxed in attach mode, as the tool relaxes them).
  No method takes a script, a selector or a raw engine command. Reading the
  status never runs the engine, and watching never starts a browser or
  keeps an idle one past its TTL.
- Gateway: `workspace.files.resolve` maps a path a tool call carried
  (relative, absolute inside the workspace, `~/…` or the `/workspace/…`
  alias) to the file browser's relative form. It is lexical: it reads
  nothing in the workspace and answers `path: null` with a reason for a
  path the browser cannot show.
- Browser tool: `batch` runs up to 20 of the tool's own actions in one call
  (fill a form and submit it, search and press Enter), stopping at the first
  failure, with one page view at the end. Every step is validated and run by
  the same code as the single action, so it passes the same gates; a batch
  also checks every step before running any, re-checks the page's address
  before each step, stops when a native dialog opens, and has a 90-second
  budget that caps every engine command in it.
- Browser tool: `get_text` (text of the first element a selector or ref
  matches, default `body`, bounded by `snapshot_max_chars`), `title` and
  `url` read the page without a snapshot. `snapshot` takes `full` (the whole
  tree with text), `selector` and `depth`.

### Changed
- Browser tool: `navigate` and `snapshot` return the page's interactive
  elements (the engine's interactive + compact view) instead of the whole
  accessibility tree, as the tool's description already said: on the pages
  measured this is 15–81% fewer tokens when the page fits (Hacker News 7,325 →
  6,210, a form 523 → 280, example.com 329 → 62). `full=true` gives the old
  view. A long article or a repository page still fills `snapshot_max_chars`;
  the interactive view packs more tokens into the same characters, so a cut
  view there costs more than before (Wikipedia article 6,521 → 9,516) — scope
  it with `selector`/`depth` or read it with `get_text`.
- Browser tool: actions answer with what they changed: `page` is `unchanged`
  (a few tokens; refs still work), `changed` (the engine's delta against the
  view the model last saw) or `new` (another URL, fresh refs), with the delta
  or the new page inline when short and a URL/title summary otherwise. After a
  click, key press, select or back the answer waits up to 5 s for a navigation
  it started to finish, so a submit does not read back the old page. Action
  answers no longer repeat the engine's own echo and bookkeeping. Measured on
  real pages: filling and submitting a form 1,969 tokens in 8 calls → 885 in
  3; a Wikipedia search 12,559 in 4 → 4,769 in 2; opening Hacker News "new"
  14,848 in 3 → 6,303 in 2.
- Browser tool: a cut snapshot says where it was cut and how to read the rest
  (`selector`, `depth`, `get_text`) instead of a bare marker inside the page
  text, and cuts on a line break.
- Browser tool: dialog messages and console lines are wrapped in the untrusted
  envelope like the rest of the page, and each console line is reported once
  instead of on every snapshot.
- Browser tool: a field value shaped like a command-line option (one token
  starting with `-` that is not a number) is refused; every value reaches the
  engine as a single argument of a command line the tool builds.

### Fixed
- Image Flows: an `image` node with two or more reference images on a
  Surplus model came back square (or in another shape the model chose)
  whatever `aspect` was set, because Surplus drops `aspect_ratio` from a
  multi-image edit. The node now names the aspect in the prompt and, for the
  Nano Banana models, adds a blank frame of that aspect as the last
  reference. `resolution` is still dropped by the provider for these edits.

## [2026.11.26] - 2026-11-26

### Added
- Desktop: **Files** (⌘⇧E, or the sidebar) browses the agent's workspace in a
  read-only panel and previews Markdown, text, code, images and PDFs. Folders
  load as they are opened. Hidden files, keys, credential files, databases
  and lock files are neither listed nor openable, and links are never
  followed out of the workspace.
- Gateway: `workspace.files.list`, `workspace.files.read` and
  `workspace.files.download` back that panel. They are Control-surface
  methods, refused to an agent's connection, and have no write counterpart.
  Images and PDFs are served through the existing ticketed download route.
- Web UI: a read-only Trading page at `/trading` shows the trading engine's
  wallets in six views: Overview (total value, PnL, gas and allocation),
  Holdings with a price chart, Orders with DCA plans, price triggers and
  brackets, History with a PnL summary, Markets (the pools a token trades
  in) and Liquidity positions. **Hide amounts** masks balances, values and
  PnL and is remembered in the browser. It says why nothing shows when
  trading is off or the vault is locked. The page has no fund-moving or
  state-changing actions: swaps, sends, approvals, order changes and every
  wallet or vault action stay in the desktop app and the CLI. Its reads do
  what any engine read does: with `unlock_mode = "auto"` a read can unlock
  the vault, the liquidity book refreshes in the background while shown,
  and a Markets search queries GeckoTerminal.

### Fixed
- Desktop: the Trade tab beside the chat no longer shows the allocation bar
  under the portfolio figures. The column is too narrow to label its
  segments, so it read as unlabelled grey blocks. The full Desk keeps the
  bar with its legend.
- Desktop: the expand/collapse chevron on each Automations row now sits with
  the row's action buttons, centred on them, instead of riding high at the
  end of the name line.

## [2026.11.24] - 2026-11-24

### Security
- Provider keys: with `[llm] provider` set to anything but `openrouter` and no
  `base_url`, AgentOS sent every model request, with that provider's API key
  in its `Authorization` and `x-api-key` headers, to OpenRouter
  (`https://openrouter.ai/api/v1`) instead of the provider, in the gateway
  and in `agentos agent` alike (OpenRouter answered HTTP 401 "Missing
  Authentication header"). `agentos configure provider` then saved that URL.
  An unset `base_url` is now the provider's own endpoint, `configure`
  replaces a saved OpenRouter URL of another provider, and a key of another
  provider is never sent to an `openrouter.ai` host: such a config fails with
  a message saying what to change (an OpenRouter key, `sk-or-...`, may still
  go there under an OpenAI-compatible provider name). If you ran a
  non-OpenRouter provider without a `base_url`, rotate that provider's API
  key.

### Added
- Desktop app, Trade tab: the holdings table (six rows or more) now has a
  small search field in the bar above it, on the desk and in the chat's BOOK
  alike. Type part of a token's symbol or name, or a `0x` run of its contract
  address; Return opens the first match's chart and Escape clears. The search
  narrows what the dust, unverified and junk chips show and never unfolds
  them; when only a folded row matches, the table says so.
- Desktop app, Trade tab: a long wallet list (six wallets or more) now has a
  search field, in the desk's wallet rail and in the wallet switcher above the
  chat's BOOK alike. Type part of a wallet's label or address, with or without
  `0x`, or paste the short form the desk prints (`0xDd58…9b19`); Return picks
  the first match. Opening a wallet menu from a button also puts the keyboard
  in the menu again, which a menu's first frame had been refusing.

### Changed
- Web UI: the chat has a fresh look. A new chat opens on a two-tone headline
  and the brand mark, with keyboard hints floating beside it. The composer is
  now a glass card with labelled pill buttons, including a new Plan mode pill
  you can toggle on and off, and the pills grow with your text-size setting.
  The thread, menus, session sidebar and icon rail, session dialogs, chat
  header, side panel, pending queue and approval card all share the same
  rounded shapes.
- Desktop trading: Holdings now hides unverified tokens (the ones marked ⚠,
  on no token list) by default. A new "unverified" chip in the Hidden bar
  shows how many there are and brings them back into the table. They still
  count in the portfolio totals; only junk and dust are left out of those.

### Fixed
- Trading: a tiny agent swap, such as a $0.05 DCA buy, no longer waits for
  approval because of its price impact. On an order that small the figure is
  the route's fee and the price feed's lag, not impact, and it often went
  over the 5% ceiling: the buy parked for approval and, unanswered, expired,
  so the DCA skipped that run. An agent order worth at most
  `trading.agent_price_impact_floor_usd` (default 1 USD) now skips the
  price-impact check; the approval threshold, the daily cap and the
  unpriced-order rule still apply. Set it to 0 to check every order as
  before. `trade status` and `trade limits` report it as
  `agentPriceImpactFloorUsd`.
- Gateway: a parent session whose interrupted turn restart recovery could
  not resume (tombstoned after its attempts, or the resume was cancelled by
  your message) is now woken once for the subagents the restart abandoned.
  Before, their wake was held back for the resumed turn and then dropped for
  good, so nothing ever told the parent what happened to those children.
  After a resumed turn the held wake stays dropped for good, so a later
  recovery of the same parent never wakes it about those children again.
- Gateway: a turn waiting on another session's task inline
  (`sessions_yield` with a `session_key`, typically a parent waiting on its
  own subagent) now gives its concurrency slot back while it waits and takes
  one back, ahead of queued turns, when the wait ends. Before, each waiting
  level held a slot: two chains of subagents at the spawn depth limit filled
  both pools at the default limits, and the deepest children did not start
  until the inline waits timed out (300 s by default).
- Sessions: counting the tokens of text that quotes a tokenizer delimiter such
  as `<|endoftext|>` no longer raises. Such a message failed its turn before
  it ran, and once the spelling was in a session's transcript (a fetched page
  about tokenizers, say) every later turn of that session failed too. The
  spelling is now counted as ordinary text, never as a special token.
- Engine: the note that tells the model a tool hook adjusted a call's
  arguments now survives when an oversized text result is shortened, before
  its first send or for history at the end of the turn. A short preview (the
  160-character head of a control-tool result, or a tail shorter than the
  note under a small cap) used to cut it off or drop it.
- Gateway: a turn that a request hook vetoed (a spend gate or a policy check,
  for example) now ends with the hook's reason instead of "The task failed
  before it could finish." This applies in chat, the CLI and channel replies.
  The task's status is unchanged (`failed`, `error_class: request_vetoed`).
  A spend-budget stop's message also keeps its original capitalization: it
  used to be shown in lowercase.
- Scheduler: a cron script killed at its timeout, or because its run was
  cancelled, has now exited before the run ends, unless it is stuck. The wait
  after the kill used to give up after one second whether or not the script
  had exited, so on a busy Windows machine a run recorded as failed could end
  while its script was still running and able to write. It now waits up to
  30 seconds for the script to exit. A script still running after that is
  stuck in a system call that cannot be interrupted (I/O on a hung network
  mount, for one), which a kill only ends once the call returns: the run then
  ends as failed, as before, and the gateway logs
  `cron.script.unkillable_after_kill` with the script's process ID. The wait
  for the script's output pipes, which a process it started can hold open, is
  still limited to a second.

## [2026.11.23] - 2026-11-23

### Changed
- Trading: bridges between Base and Robinhood Chain now go through the
  **AgentOS DEX** (`/v1/bridge/*` at `trading.aggregator_base_url`) instead of
  calling Relay directly. This covers the desktop Bridge ticket, `agentos
  trade bridge` and the `wallet-trading` skill. The gateway asks Relay and
  Across and quotes whichever delivers more; the wallet signs one call to the
  `AgentOSBridge` contract, which takes a 5 bps fee and deposits the rest into
  the chosen bridge. The engine decodes that call and checks it against the
  order before signing, and encodes its own exact approval. A quote and an
  order now name the bridge (`provider` is `relay` or `across`) and carry
  `refundGuaranteed`; the desktop, the CLI and the desk agent say so when a
  bridge does not promise a refund. `minOut` is now the bridge's own committed
  floor less the 1% re-quote tolerance. A `failed` fill status only fails the
  order after it has lasted two minutes, since Relay may still retry or refund.
  New error `trading.bridge.no_route` (exit 2) when neither bridge carries the
  amount. `trading.relay_base_url` is no longer used; a config file that still
  sets it keeps loading. Orders parked before the upgrade still run. See
  [`docs/bridge.md`](docs/bridge.md).
- Desktop: the built-in pet is now called **Luma** (Settings › Appearance ›
  Pet) instead of AgentOS. An install seeded by an earlier release picks up
  the new name on the next launch; a pet you placed under the same slug keeps
  its own name. The slug stays `agentos`, so the active pet and its saved
  settings carry over.

## [2026.11.22] - 2026-11-22

### Added
- Desktop: the Liquidity tab shows each position's **Market cap range (USD)**,
  the market cap of the pool's token at each end of the range the position
  provides liquidity over (`$2.93M – $3.05M`). It is a column of the desk's
  table and a line on each card of the BOOK beside the chat. A position whose
  token supply or quote price is not known shows a dash.
- Trading: `trading.status` (and `agentos trade status --json`) reports per
  chain what the engine has sent that chain's RPC since the gateway started,
  as `rpcUsage`: HTTP requests, JSON-RPC calls by method and failed requests,
  for the configured endpoint (`rpc`) and for the public node the bulk
  balance read tries first (`read`). A batch counts each of its items, as a
  metered provider bills them. A request counts as failed when it got no
  answer (timeout, connection error), an HTTP status of 400 or above, or a
  body that is not JSON; a JSON-RPC error inside an HTTP 200 is an answer
  and is not counted. No URL is included, and a chain the engine has not
  used yet reads `null`. The gateway also logs one
  `trading.rpc_usage` line per chain about once an hour with what was sent
  since the last one.

### Changed
- Desktop: Settings is rebuilt so every page shows its state and the next
  step first. It opens on a new **Overview**, a setup checklist, and the rail
  gains icons, a search field and a dot on any section that needs attention.
  Two new sections: **Memory** sets up what the agent remembers (Remembered,
  Knowledge, Try it, Setup) and **Capabilities** sets up web search, image
  generation and voice. Providers now leads with the active provider and its
  key test, explains a refused key in one plain sentence above the
  provider's own message, and lists the others under a filterable **Switch
  provider**. Channels, Environment, Skills and Trading open on a summary
  whose figures jump to what they count, and an empty Channels page is a
  single **Add channel**. Gateway leads with its state and Start, Stop and
  Restart; routing modes, the gateway run mode and the
  Touch ID level are cards that each say what they do; and knobs most
  people never touch fold away.

### Fixed
- Trading: the wallet sync catches up after downtime in wide windows and
  keeps its place. A gateway that had been off walked the gap in 2,000-block
  windows and saved its cursor only at the end, so one failed request threw
  away everything read and the next pass started over: an install off for
  18 days owed about 43,000 requests that all had to succeed in one go. The
  gap is now read in windows of 100,000 blocks on Base and 30,000 on
  Robinhood Chain, each booked before the next is read, and the cursor
  moves past each one, so an interrupted catch-up resumes where it stopped.
  A full resync (`agentos trade sync --full`) sweeps in the same windows,
  two requests a window instead of two per 2,000 blocks. A window the node
  refuses for its size is still halved; a refused key or a rate limit
  (HTTP 401, 403, 429) is not, and ends the pass after one request. A pass
  with nothing to catch up sends exactly what it did. Base's block time is
  now reported as 0.2 s (`blockTimeS` in `trading.network` said 2 s).
- Trading: a token whose `balanceOf` never answers (an airdropped token that
  reverts, say) is no longer asked again on every sync pass, for every
  wallet, on the configured RPC. An ordinary pass leaves it out; the hourly
  full read, a resync and any pass that sees it move still ask, and the
  wallet's read stays `partial` until it answers. Measured on a metered
  endpoint, one such token was 2 of the 18 billed calls of every steady
  pass for 2 wallets on 2 chains; the pass is now 16.
- Trading: a changed `trading.rpc_urls`, or `RPC_BASE_URL` /
  `RPC_ROBINHOOD_URL`, reaches the engine without a restart. Liquidity reads
  switched at once, but the wallet sync, orders and the network strip kept
  the endpoint they started with until the gateway restarted. They now
  switch on their next request; work already in flight finishes on the old
  endpoint.
- Trading: the background sync pauses a chain whose RPC refuses the key. An
  endpoint answering HTTP 401 or 403 (a deactivated or wrong key) was asked
  again on every pass for every wallet, and each refusal was logged: about
  24,700 refused requests in a week from one gateway. After two refusals in
  a row the background sync leaves that chain alone for 1, 2, 5, then 15
  minutes at a time; its wallets read `failed` with the refusal as the
  reason, a resync tries at once, and the first answer or a new URL ends
  the pause. Timeouts, rate limits and server errors never pause it. The
  change is logged once each way (`trading.rpc_key_refused`,
  `trading.rpc_key_accepted`).
- Trading: the allowance review no longer re-reads itself. Every
  `trading.allowances.list` started an Approval-log scan whose end
  broadcast `trading.changed`, which made clients list again, so an open
  Tools tab or Allowances sheet looped as fast as the client debounces (an
  estimated 250 to 600 billed calls a minute, on every chain). The logs are
  now read at most once a minute per wallet and chain (`--full` rescans at
  once, and an approval the engine sends shows at once), while every listed
  allowance is still read live, so a revoke is gone at once.
  `trading.changed` (`reason: "allowances"`) goes out only when a pair was
  added or a catch-up ended.
- Trading: trigger and bracket cards show the wallet's balance from the
  ledger, which the sync keeps current, instead of reading it on the RPC on
  every list: one call per live trigger and two per bracket, every 30 s and
  on every `trading.changed` while the desktop shows them. A trigger that
  fires still reads the balance it sizes the order from on the chain.
- Trading: a token whose contract names no symbol (junk, or not a token at
  all) is read from the chain at most once an hour instead of on every
  holdings read, which cost four calls each time. A token list that names
  it still wins at once.
- Trading: a submitted order with no receipt costs one receipt poll per
  housekeeping pass instead of about five, for up to six hours, and no
  longer holds DCA buys and trigger checks back about 6 s per stuck order.
- Trading: `trading.network` (the network strip) reads the fee history at
  most once a minute per chain, so a desktop poll costs one call per chain
  instead of two most of the time; `--fresh` re-reads both, and signing
  reads its own fees.

## [2026.11.21] - 2026-11-21

### Changed
- Trading: the AgentOS DEX is the only swap provider; the Uniswap Trading
  API provider is removed from the engine, the CLI and the desktop app.
  Tokenised stocks already route through the DEX's own Uniswap source, so
  nothing needed a Uniswap API key any more.
  - Desktop: the provider menu is gone from the Trade tab (the venue pill
    beside "Last sync" on the desk, and the route seat under the desk chat's
    composer), and Settings › Trading no longer has the AgentOS DEX / Uniswap
    switch or the Uniswap API key card; it keeps the AgentOS DEX row with
    **Test connection**.
  - Config: `trading.provider`, `trading.uniswap_api_key` and
    `trading.uniswap_api_key_env` no longer exist. A config that still has
    them boots: they are dropped on load and the file is backed up first, so
    the key stays recoverable from `config.toml.backup.*`. The
    `UNISWAP_API_KEY` environment variable is no longer read.
  - CLI: `agentos trade provider` is removed, and `agentos trade probe` takes
    no `--provider` / `--api-key` (it checks the AgentOS DEX). `agentos trade
    status` no longer shows an API key row or a providers table.
  - RPC: `trading.setProvider` is removed; `trading.probe` ignores `provider`
    and `apiKey`; `trading.status` no longer carries `apiKeyConfigured` and
    lists one provider.
  - Orders: a row that still records `provider: "uniswap"` (parked for
    approval before the upgrade) is priced and built by the AgentOS DEX. When
    the DEX's Uniswap source cannot take a pair, the DEX's own error is
    returned; there is no second provider to fall back to.
  - The engine no longer signs Permit2 typed data for a swap at all (only the
    Uniswap provider could ask for it); `trading.permit_refused` and
    `trading.no_api_key` are no longer raised.
- Trading: the token registry is now AgentOS's own token lists
  ([agent-os-token-list](https://github.com/use-agent-os/agent-os-token-list)),
  the ones the AgentOS DEX uses, instead of CoinGecko's: `base_tokens.json`
  and `base_stock_tokens.json` on Base, `robinhood_tokens.json` and
  `robinhood_stock_tokens.json` on Robinhood Chain. They decide which tokens
  the Trade tab's search, `agentos trade tokens` and the portfolio mark
  `verified`, and which are tokenised stocks (Base's Coinbase stocks such as
  AAPLc are now known too). The gateway re-checks each list every 15 minutes
  with its ETag and takes a download only when its version is newer, so a new
  release of a list is picked up without a restart and never rolled back; a
  list that cannot be reached is retried after 2, 5 and 15 seconds, then once
  a minute, while the held copy keeps answering. A token the old registry
  listed and these do not is still found by address or through DexScreener,
  and now shows as unverified.
- Trading: tokenised stocks swap through the AgentOS DEX with no Uniswap API
  key. The DEX carries Uniswap as a second liquidity source, so a pair with a
  stock on either side is quoted with `source=uniswap` (and a pair 0x refuses
  that the stock flag missed is asked there once); every other pair is still
  quoted by 0x, as before. The quote and the order keep
  `provider: "aggregator"`.

### Fixed
- Gateway: a failure the gateway meant to log and move past no longer turns
  into a `TypeError`. Seven log calls passed `event=` beside the log line's
  own event name, which the logger refuses at every log level, so the error
  each one sat behind escaped instead of being absorbed: one WebSocket
  connection that could not be sent to stopped a session event or an approval
  frame from reaching the connections after it, an event payload that could
  not be serialized raised into the sender, one failing approval listener
  kept the others from hearing about the change, and a trading event that
  could not be broadcast failed the action that emitted it (always, when
  `TradingService` is used with no transport wired). The field is now logged
  as `event_name`.

## [2026.11.20] - 2026-11-20

### Added
- Desktop: send a holding straight from its row. Trade → Holdings now shows a
  **Send** button beside Swap on each row; it opens a dialog with the
  recipient address (or one of your other wallets, one click), the amount with
  **25% / 50% / 75% / Max** buttons, and **Send now**. The token, chain and
  paying wallet are the row's. Max keeps a little back for gas on an ETH row,
  a mangled checksum or the paying wallet itself is refused, and the second
  click confirms the full address and amount, since a send cannot be undone.
- Pinned sessions are shared. A session can be pinned from the Web UI or the
  desktop app (right-click → **Pin** / **Unpin**), from the CLI
  (`agentos sessions pin|unpin <id-or-name>`), or by asking the agent in chat
  ("pin this session", "pin the session called api-refactor" — the new
  `session_pin` tool). Pins are now stored on the gateway (`sessions.pin`;
  `sessions.list` rows carry `pinned` / `pinnedAt`, and `includePinned`
  returns pinned sessions beyond the page) instead of in each client, so
  every client shows the same **Pinned** section. In the desktop app that
  section now sits at the top of the sidebar, above Projects. A pinned
  session stays listed however old it is, and pinning does not bump its
  last-activity time. Pins an older build kept in the browser or the desktop
  app are handed to the gateway on first load.
- Desktop: bridge between Base and Robinhood Chain from the ticket, without
  asking the agent. The full desk's ticket head now switches **Swap | Bridge**,
  and the BOOK beside the chat (Chat → Trade) has a **Bridge** tab next to
  Swap. The bridge form is the swap form's twin: wallet, the chain paid on,
  amount with Max and the percent chips, a live Relay quote (what arrives, the
  floor, fees, the fill estimate) and a confirm sheet as the only way out. It
  moves ETH, or the USD stable (USDC on Base, USDG on Robinhood Chain); the
  receive side is always the same asset on the other chain. A manual bridge
  runs at once, behind Touch ID when that is on, and is followed on Orders.
- Desktop: a **Hide balances** button (the eye in the wallet head) masks every
  wallet figure as `******` — the total, today's move, the Unrealized /
  Realized / Cost basis / Gas tiles, each wallet's total in the rail and the
  switcher, the Amount, Value and Unrealized columns of Holdings, Liquidity
  totals and positions, and the balances in the swap ticket and token picker.
  Their hover titles, PnL colours and rates go with them. It is one switch for
  the full desk (Trade) and the BOOK beside the chat (Chat → Trade): hiding in
  one hides in the other, and the choice is remembered across launches. Token
  prices and 24h moves stay visible, and the sheet that removes a wallet still
  states what the wallet holds.

### Changed
- Deferred tool loading. `session_pin`, `goal` and `propose_setup` join the
  deferred set, which now holds 34 rarely used builtins; deferral cuts a stock
  request from 73 to 40 tool schemas.
- The periodic memory review saves far more of what the user tells the
  agent. It now goes through every message the user sent, lists the durable
  facts (including ones mentioned in passing while asking for something
  else), checks each against `USER.md` and `MEMORY.md`, adds what is missing
  and replaces values that changed, and leaves out small talk, passing moods
  and events, one-off questions and the task itself. Before, it saved what
  "stood out" and skipped anything tied to the current task, which is where
  most such facts are said.
- `USER.md` is now described to the model as a short profile (name, how to
  address the user, language, role, how they like answers) and every other
  durable fact goes to `MEMORY.md`, the larger store. The memory tool and
  the system prompt used to disagree, and nearly every fact went to
  `USER.md`, which filled up while `MEMORY.md` stayed mostly empty.
- When a value changes, the model is told to replace the entry holding it
  and keep that entry's other details, and the review keeps one topic per
  entry. Before, a replace for a new value could rewrite a multi-fact entry
  with only that value and delete the facts stored beside it.
- The memory tool tells the model that a nearly full curated store is no
  reason to skip a fact: merge related entries, shorten wordy ones or use the
  other store, and do not drop a fact that is still true just to make room.
- The `memory_nudge.review_done` log line reports the review turn's own
  `input_tokens`, `output_tokens` and `iterations`.

### Fixed
- Desktop: a holding's Swap button no longer fills the ticket with the same
  token on both sides. When the token it puts on the pay side (say ETH) was
  already the receive token, or the receive token sat on the other chain, the
  receive side now goes back to token select instead of showing ETH → ETH and
  "Pick two different tokens".
- Desktop: picking another wallet in the swap ticket's **From wallet** menu
  now clears the pay amount. It used to keep the amount typed (or filled by
  Max) for the previous wallet, so the ticket could show an amount the new
  wallet does not hold.
- Desktop: the Liquidity tab in the BOOK beside the chat (Chat → Trade) no
  longer squeezes the desk's six-column table into the narrow rail, where the
  range, deposit and value columns printed over each other. Each position is
  now a stacked card: pair and value on top, the range bar across the full
  width, then Deposited and Unclaimed as labelled lines, with Collect and
  Remove underneath. The full desk's Liquidity table is unchanged.
- Desktop: a long amount on the Swap or Bridge ticket no longer gives the
  ticket a sideways scrollbar. A nine-digit receive amount (say
  `104,356,182.822803` of a low-priced token) ran out of its leg and pushed the
  whole form wider than its column. The pay and receive figures now shrink to
  fit the room beside the token button; one too long even at the smallest size
  ends in an ellipsis, with the full figure on hover.

## [2026.11.19.post2] - 2026-11-19

### Added
- Desktop: the BOOK beside the chat (Chat → Trade) has a **Liquidity** tab,
  the same LP positions table as the full desk's Liquidity tab — every
  wallet's positions across chains, with refresh, Collect and Remove. A
  Collect or Remove parks its order and opens the Orders tab to approve it.

### Fixed
- Curated memory no longer starts out holding its own instructions. A new
  workspace was seeded with a `MEMORY.md` and a `USER.md` explaining what each
  file is for, and those are curated stores: the text took 630 of the
  4,000-char `MEMORY.md` budget (as eight entries after the free-form
  migration) and 325 of the 2,000-char `USER.md` budget, was injected into
  every prompt as if the agent remembered it, and was never what a full store
  gave up. When memory filled, real facts were removed instead. New
  workspaces, including `workspace/agents/<id>/`, now get both files empty;
  the guidance was already in the system prompt. In existing workspaces that
  text is left out from now on: entries that are exactly the old template (or
  its migrated pieces) are dropped, a template you only filled in or added to
  keeps what you typed, and anything edited or merely similar is left alone.
  Read-only commands (`agentos memory status`, `memory curated get`, `memory
  forget --dry-run`) show it gone without writing anything; the next turn or
  the first write removes it from the file, without a `.bak` file.
  `agentos memory status --json` counts drop by the removed untracked entries.
- Wrapping ETH into WETH, or unwrapping WETH back to ETH, with a swap through
  the AgentOS DEX no longer fails with "swap target … is not a contract this
  desk trusts" or "swap transaction has an implausible 'to'". The DEX sends
  that pair straight to the chain's WETH contract (no router, no fee); the
  desk now accepts it only for the WETH pinned in code for Base and Robinhood
  Chain, and only as exactly `deposit()` or `withdraw(amount)`, re-encoding
  the calldata itself before signing. Nothing needs adding to
  `trading.aggregator_trusted_spenders`.
- Desktop: in the BOOK beside the chat, opening an automation's history no
  longer pushes the "Finished" filter chip onto a second line. The filter
  row now stays put above the list, and only the list scrolls, so the
  scrollbar no longer takes width from the chips.

## [2026.11.19.post1] - 2026-11-19

### Added
- Desk → Trade: the swap box and the Confirm swap sheet now show an
  **AgentOS DEX Fee** row, the fee the AgentOS Aggregator takes on the swap,
  in the token you sell (e.g. `0.02 USDC` for 0.2% of 10 USDC). The quote RPC
  (`trading.quote`) carries it as `swapFee` (`bps`, `pct`, `symbol`,
  `amount`, `amountRaw`), or `null` when the provider charges none.

### Changed
- The default swap provider is now shown as "AgentOS DEX" instead of
  "AgentOS Aggregator" everywhere it is displayed: the desktop's Trading
  settings, provider menu and quotes, `agentos trade` output, allowance
  spender labels and the docs. The provider id stays `aggregator`, so
  `trading.provider`, `agentos trade provider aggregator` and every
  `trading.aggregator_*` key are unchanged.
- Desktop: the Automations cards (the Trade tab's Automations, and the BOOK
  beside the chat) are about half as tall. The state word and the figures
  share one line, and the controls sit beside the head instead of on a row
  of their own; in the narrow BOOK the name keeps the head row and the
  controls sit beside the state line. A truncated figures line shows in
  full on hover.

### Fixed
- Desk → Liquidity: a long pool line under the pair (wallet, protocol, fee
  tier, NFT id such as `Uniswap V4 · dynamic · #1933797`) no longer runs
  over the Range column. It now ends with an ellipsis at the edge of the Pool
  cell, and hovering it shows the whole line.

## [2026.11.19] - 2026-11-19

### Added
- `trading.aggregator_trusted_spenders`: a list of extra contracts an
  AgentOS Aggregator quote may name as the approval spender and swap target,
  on top of the built-in AgentOS Router and 0x AllowanceHolder. When the
  gateway moves to a new contract, the operator can add its verified address
  (`agentos config set trading.aggregator_trusted_spenders '["0x…"]'`)
  instead of waiting for a release. It only adds to the built-in pins, the
  spender must still be the swap target, each entry is checked as a 0x
  address (EIP-55 for mixed case, zero address refused), and it applies on
  the next quote without a restart. Operator-only, like every `trading.*`
  key. The "not a contract this desk trusts" errors now name the key.

### Fixed
- Swaps through the AgentOS Aggregator signed again once the gateway quoted
  through the AgentOS Router (contract mode). The desk only trusted 0x's
  AllowanceHolder, so every ERC-20 sell failed with "approval names spender
  0x4cf9…530c, which is not a contract this desk trusts" and every native
  sell with "swap target … is not a contract this desk trusts". The Router
  (`0x4cf93bac8920b1efc92b0d2c84dcbe56802e530c`, the same immutable contract
  on Base and Robinhood Chain) is now pinned alongside AllowanceHolder, as
  both spender and swap target; an approval must still name the same
  contract the swap is sent to, and allowance lists label it
  "AgentOS Aggregator (AgentOS Router)".

## [2026.11.18.post2] - 2026-11-18

### Added
- A memory review before compaction. Right before a proactive or manual
  compaction summarises a private chat, the memory review runs once, so facts
  only the older messages hold can still be saved. It can only add new
  entries and append notes (replace, remove and overwrite are refused in
  it). It is bounded by `[memory.nudge] timeout_seconds` and the compaction
  comes out the same whatever it did; it is skipped for compactions forced by
  a full context, for cron, sub-agent, group and channel sessions, within two
  user turns of another review, and when the compaction would summarise
  nothing anyway (`nothing_to_compact`, decided before any model call). Turn
  it off with `[memory.nudge] before_compaction = false`. Each decision is
  logged as a `pre_compaction_review` event (`ran`, `timeout`, `error`,
  `cancelled` or `skipped`).
- Memory lineage and `agentos memory forget`. Curated entries and note blocks
  now record which session wrote them (and whether the model, the memory
  review or an operator did). `agentos memory forget --session
  <full id or key>` previews (`--dry-run`) or removes what the selected
  sessions taught the agent: curated entries with an origin from them, the
  note blocks they saved where every copy of that text in the note is theirs
  (a block edited or extended since, or one another session or the user also
  wrote, is reported as `unmatched` and left alone; nothing else in the note
  changes, line endings included), and their session index documents. The
  sessions are then kept out of indexing. What a forget could not remove keeps
  its lineage, so running it again retries. One forget runs at a time per
  agent. Transcripts, turn-capture files,
  checkpoints and untracked text are not removed, and the report says so.
  `agentos memory status --json` counts tracked and untracked curated entries.
  RPC: `memory.forget` (Control only).

### Fixed
- Memory index writes no longer collide. The index holds one database
  connection, and two writes at once (session indexing next to a
  `memory_save`, or a session delete while a note was being indexed) failed
  with `cannot start a transaction within a transaction` or committed half of
  the other write. Index writes now take turns, and a cancelled one rolls back.
- A memory review that timed out, failed, was stopped, was refused by a spend
  budget or found no provider no longer leaves an `[interrupted]` or
  `Error: ...` row in the conversation. The review is an internal turn whose
  reply is never kept, but the error and cancel paths still wrote a row,
  which the next turn replayed as context, which made a pending proactive
  compaction skip, and which a manual compaction then summarised.
- The memory review's `memory_nudge.review_done` log line no longer includes
  the text it saved, replaced or removed (it kept up to 120 characters per
  write, which outlived `agentos memory forget`). It now lists each write as
  tool, target or note path, and action, with the counts as before.
- `[memory.nudge]` and `[memory.recall]` changes no longer report that a
  gateway restart is needed: they apply on the next turn. `agentos config set
  --config` says per key whether a running gateway applies it on its own.
- Deleting a session now removes its derived memory index document, so memory
  search stops returning hits from a conversation that no longer exists. What
  the session taught the agent stays (see `agentos memory forget`).
- Trading: `agentos trade lp positions` (the read an agent runs when asked for
  a wallet's liquidity) searched the chain for Uniswap V4 positions from
  nothing every time, although the Liquidity tab had already found and saved
  them. On Robinhood Chain that search takes most of the 25 s budget for a
  vault of several wallets and can come back partial. It now verifies the
  saved position ids first and searches only for a wallet whose NFT balance
  they do not account for, and the ids it finds are kept for the Liquidity
  tab too.

## [2026.11.18.post1] - 2026-11-18

### Added
- Desktop: a Uniswap V4 row on the Trade tab's **Liquidity** tab has
  **Collect** (when fees are owed) and **Remove** (the whole position, fees
  included). Each prepares the same order the desk's chat does and moves to
  the Approvals tab, where its card is approved; nothing is signed before
  that. Positions on Uniswap V2 and V3, Aero and Aerodrome are still listed
  only.

### Fixed
- Trading: Uniswap V4 positions went missing from the Liquidity tab and from
  `agentos trade lp positions` on Robinhood Chain, and on Base for a user with
  their own RPC endpoint. Robinhood Chain's public node stopped serving the
  whole Transfer history: it now serves a one-wallet filter over 10,000,000
  blocks and a many-wallet one over 100,000, and the search asked for every
  wallet in one filter, which needed over a thousand requests and ran out of
  time with nothing found. The search now walks one wallet at a time at the
  span the node states (twelve requests a wallet), and a search that ran out
  of time but found something goes on at the next refresh instead of waiting
  fifteen minutes. On Base the search asks the configured endpoint
  (`trading.rpc_urls`) for the history before the public node, which refuses
  `eth_getLogs` from a busy address.

## [2026.11.18] - 2026-11-18

### Added
- Desktop: the Trade tab has a **Liquidity** tab that lists every liquidity
  position the desk's wallets hold, the way a wallet tracker does: Uniswap
  V2, V3 and V4, Aero (Slipstream and basic pools) and Aerodrome, on Base and
  Robinhood Chain. Each row shows the pair, the range with the pool's price
  marked on it, what is deposited, unclaimed fees, gauge rewards and the
  value; positions staked in a gauge are found too. Out-of-range positions
  come first, and the table can be narrowed by protocol, wallet and chain.
- `trading.lp.book`: the liquidity book behind that tab (`docs/lp-book.md`).
  It is built to make few RPC calls. Nothing is read until someone asks; an
  answer comes from the ledger's cache and a refresh runs behind it when the
  cache is older than a minute. One refresh batches every wallet of a chain
  into the same multicalls, position ids are read from the enumerable
  managers and cached, and gauges are walked only on a wallet's first read,
  after its balances moved, on an explicit refresh and every six hours. A
  wallet with no positions costs one multicall per chain. Uniswap V4
  positions already found are re-read without repeating the log search.
- Desktop: the trading desk's Wallets column offers **Manage wallets** under
  *Create new* and *Import*, and the desk head's wallet menu offers it too.
  The wallet manager was reachable only from the BOOK's wallet menu before.

### Changed
- The Trade tab's confirm sheet asks you to type `confirm` instead of
  retyping the amount before it sends a swap worth more than 1,000 USD.
  Retyping the amount no longer unlocks Swap now; the word is matched
  ignoring case and surrounding spaces.
- Robinhood Chain explorer links (transactions, tokens, addresses in the
  trading desk, `trading.*` RPC results and the bundled Robinhood skills)
  now open on Etherscan (`https://robin.etherscan.io`) instead of
  `robinhoodchain.blockscout.com`.

### Fixed
- Desktop: the trading desk no longer shows "Syncing" all the time once
  many wallets are imported. The engine syncs every wallet × chain one after
  another; with 15 wallets on Base and Robinhood Chain a pass took 20–55 s
  against a 30–60 s loop, so the flag was on ~70% of the time and the head
  read as stuck. `trading.status` and `trading.portfolio` now carry
  `syncKind` (`background`, `requested`, `initial`), and the desk shows
  "Syncing" only for a resync, a new wallet's first sweep or a rebuild; the
  routine pass shows "Last sync …" instead. A resync asked for while the
  routine pass runs is folded into that pass, which then shows. Older
  engines without `syncKind` keep the old behaviour.
- Desktop: picking one wallet on the trading desk (full desk or the BOOK
  beside the chat) now scopes the Orders, Approvals and Automations tabs to
  that wallet, as Holdings and History already were. Orders are fetched with
  the wallet filter `trading.orders.list` already had; DCA mandates, price
  triggers and brackets are kept by their wallet, and a mission by the
  wallets its contract's `Wallets:` line names (a hand-written mission that
  names none stays visible). The Automations badge counts only that wallet's
  asks. Opening an order from a notification switches back to all wallets so
  the order is in view.
- Desktop: the Markets tab's column head lines up with the values under it.
  The head and each pool row are separate grids that share one column
  template, and the head's last (action) cell was empty, so its `auto` column
  collapsed to 0px while each row's held the open and Swap buttons. The head's
  flexible columns ran up to ~100px wider, leaving TVL, Vol 24h, Price, 24h
  and Age labels to the right of their values. The head now sizes that cell
  with an invisible copy of the row's buttons.
- mem0 recall works on mem0 2.x. mem0 2.x moved search scoping into
  `filters={"user_id": ...}` and rejects a top-level `user_id` with a
  `ValueError`, which the provider caught and logged, so with the mem0
  provider enabled every turn recalled nothing. The provider now reads the
  installed client's `search` signature once at startup and calls it in the
  matching shape (`filters` + `top_k` on 2.x, `user_id` + `limit` on 0.1.x and
  1.x); the curated replace/remove lookup uses the same shape. A search mem0
  rejects for its scope is logged as a warning naming the call shape, the
  installed mem0ai version, and what to do.
- Curated memory's "stop retrying" cutoff is counted per session. The
  workspace's `MEMORY.md` / `USER.md` store is shared by every session in the
  process, and one failure counter let two sessions consolidating at the same
  time trip each other into the terminal state after three combined failures.
  The `memory` tool now keys the streak by session; RPC and CLI callers keep
  the single shared streak they had.
- Curated memory takes its write lock beside the real file when `MEMORY.md` or
  `USER.md` is a symlink. Writes already went through the link to the real
  file, but the lock sat beside the link, so two workspaces linking to the same
  file each had their own lock and could interleave a read-modify-write and
  lose an entry. If the real file's directory cannot hold a lock file, the
  lock falls back to the old location.
- The external memory provider no longer keeps facts the curated `memory` tool
  has replaced or removed. Only adds used to be mirrored, so mem0 went on
  recalling edited and deleted entries. Replace and remove are now mirrored
  too, with the full text of the old entry. mem0 stores each curated entry
  verbatim, tagged with a hash of its text, and on replace or remove deletes
  only the records carrying that tag. Entries mirrored by earlier versions
  have no tag and are left in place; see `docs/features/memory.md`.

## [2026.11.17.post2] - 2026-11-17

### Added
- Proactive memory recall (`[memory.recall]`, on by default). Before each
  interactive turn a keyword search of the memory notes runs with the user's
  message and strong matches are added to the turn as a fenced
  `## Recalled Memory` block. When the message asks about the past ("what did
  we decide last time", "hôm trước mình chốt gì") and nothing strong turned
  up, a deep recall runs a wider search and one small-model call that
  summarises what is relevant or answers NONE (`mode = "escalate"`; also
  `always` / `off`). Both lanes have hard deadlines and never fail the turn.
  Heartbeat, cron, sub-agent, inter-session, group and channel turns are
  skipped. `agentos memory recall status|pause|resume --session <key>` (RPC
  `memory.recall.status` / `memory.recall.set`) shows what was injected and
  pauses it per session; the settings are under Settings › Memory.
- The system prompt's Memory Recall section tells the agent to call
  `memory_search` before answering anything that depends on past work it does
  not have in context, and not to search again when the context already
  answers.

### Changed
- Deep memory recall uses the session's chat model by default. With
  `[memory.recall] provider`/`model` empty, it calls the model the session is
  chatting with this turn: the pinned session model, else the agent's model,
  else a router hold, else the primary `[llm]` model. It goes through the
  turn's own provider credentials, so `[auxiliary]` no longer applies.
  `AGENTOS_MEMORY_RECALL_MODEL` / `[auxiliary.tasks.memory_recall]` and
  `[memory.recall] model` still take precedence. The recall call always runs
  with thinking off. `agentos memory recall status` and
  `memory.recall.status` show which model ran and the rule that chose it.

### Fixed
- MCP OAuth refresh reaches the authorization server's token endpoint. The
  2026.11.17 fix refreshed tokens on time but sent the refresh to `/token` on
  the MCP server's own origin, because the SDK only learns the real endpoint
  while signing in and the client serving tools never signs in. For a server
  whose authorization server is on another host (Typefully:
  `mcp.typefully.com` signs in at `api.typefully.com`) that request was a 404,
  so every refresh failed and the server asked for sign-in again within the
  hour. The discovered metadata is now saved with the tokens and used for
  refreshes. A sign-in made on 2026.11.17 did not save it, so such a server
  asks for one more sign-in after upgrading.
- Lowering `curated_memory_char_limit` / `curated_user_char_limit` below an
  existing entry no longer makes the curated store treat the clean file as
  drift and refuse every write (remove included) while writing a `.bak` each
  time. The oversized entry can be removed or replaced; the limit still
  applies to the result.
- `memory.curated.batch` and the `memory` tool's `operations` return an error
  instead of raising `TypeError` when an operation's `action`, `content` or
  `old_text` is not a string.
- Curated memory RPC/CLI operations and memory status read the curated char
  limits from the live config, so a limit changed with `config.patch` applies
  without a restart, as it already did for the `memory` tool.

## [2026.11.17.post1] - 2026-11-17

### Added
- Desktop: *Manage wallets* can tick several wallets (or *Select all*) and
  remove them together under one vault password, through the new
  `wallet.removeBatch` RPC. The list is all or none: a wrong password or an
  address no longer in the vault removes nothing. Each wallet's DCA mandates
  and triggers end with it, as with `wallet.remove`.

### Fixed
- The Trade tab no longer takes minutes to open with many wallets. Every
  unlisted token a wallet holds is re-judged as junk once a day, and the
  portfolio and balances reads did it one DexScreener request per token, in a
  row: 15 wallets holding ~370 airdropped tokens took ~3 minutes on the first
  read of the day, and those reads filled the connection's request slots, so
  the desk's chat sat on "Opening the desk" too. Due tokens are now judged
  together (one request per 30 tokens, a few in flight at once; ~2 s for the
  same set), and concurrent reads share one pass instead of each repeating it.

## [2026.11.17] - 2026-11-17

### Security
- The container's `compose.yaml` keeps the key that seals the wallet vault's
  auto-unlock password on its own volume (`agentos-vault-keys`,
  `AGENTOS_VAULT_KEK_DIR=/var/lib/agentos-vault-keys`). The container's home is
  inside the state volume, so the key sat in the same volume as the
  `unlock.key` it opens, and the documented backup archive of that volume
  opened every wallet by itself. Setting `AGENTOS_VAULT_KEK_DIR` on a vault
  that already auto-unlocks is no longer a lockout: the key is still read from
  the platform's default directory, the password is sealed again under a key in
  the new directory at the next auto unlock (`vault.unlock_key_moved`) and the
  old key is deleted. Both directories are on the sensitive-path floor. A
  container run without the second volume behaves as before; the backup docs
  now say what its archive carries.
- `env.reveal` from an agent's connection refuses every name any catalog
  source classifies as secret. The catalog used the first source's
  classification, so a skill manifest (which an agent can write) declaring
  `secret: false` unmasked another skill's key, a provider key it listed
  first, or a token only the operator's `.env` held; `env.list` showed the
  same value in full. A name is now secret if any source says so, and an
  agent never reads a credential-shaped, `AGENTOS_*`, gateway-reserved or
  runtime-steering name whatever a skill declares (`env.list` masks the same
  set for an agent). The operator and the web console are unchanged.
- A connection the gateway recognizes as an agent's (agent token, spawned
  process, exec window) can no longer change where model and embedding calls
  go, the spend ceilings or the agent definitions. Refused on every config
  writer (`config.set`/`patch`/`apply`, onboarding): `llm.base_url`,
  `llm.proxy`, `agentos_router.judge_base_url`/`jev.base_url`,
  `memory.embedding.*base_url`, `memory.provider.mem0.*_base_url`, the image,
  audio and X search `base_url`s, `search_proxy`/`search_use_env_proxy`, a
  provider profile's `base_url`/`proxy`/`router.judge_base_url`, a channel's
  `api_base`/`webhook_url`/`gateway_url`/`command_request_url`/IMAP and SMTP
  host and port (a new channel keeps the defaults), `budgets.*` and `agents`.
  `agents.create`, `agents.update` and `agents.delete`, which wrote the agent
  list without `commit_config`, now refuse an agent's connection with
  `agent.operator_required`. The list lives in `agentos.config_roots`
  (`AGENT_REFUSED_CONFIG_ROOTS`, `OPERATOR_ONLY_ENTRY_FIELDS`). The web
  console (unbound on loopback), the desktop app and the operator's CLI are
  unchanged, and a file edit of these settings applies as before.
- An ACP **Always allow** no longer covers programs that delete data or run
  code they are handed. `rm`, `rmdir`, `dd`, `mkfs*`, `shred`, `truncate`,
  recursive `chmod`/`chown`/`chgrp`, interpreters (`python*`, `py`, `node`,
  `deno`, `bun`, `ruby`, `perl`, `php`, ...), shells, `uv run`, `uvx`,
  `pipx run`, `npx`, `npm exec`/`run`/`test`, `pnpm dlx`/`exec`, `yarn dlx`,
  `make`, `cargo run`, `go run`, `docker`, `podman`, `kubectl`, `curl`,
  `wget`, `find -delete`/`-exec` and `git push`/`reset`/`clean`/`checkout`/
  `restore` always ask, matched on the program's file name (case-insensitive,
  `.exe`/`.cmd`/`.bat`/`.ps1` dropped, links followed) with the subcommand
  found anywhere in the command, so a flag in front of it does not hide it.
  Grants remembered for these before the upgrade stop matching. Operators
  will see more prompts for interpreters and runners; `git log`, `git status`,
  `ls`, `npm install`, `cargo build` and the like are still remembered.
- Output redaction now masks wallet material it used to pass to the model and
  transcript verbatim (WAL-09): a secret the gateway holds — a skill hot-wallet
  key (`UNIV4_LP_PRIVATE_KEY`, `POOLSFUN_PRIVATE_KEY`, …), the vault password —
  is registered by value and masked wherever it appears in tool output, so
  `printenv NAME`, `echo $NAME` and bare prints are covered, not only
  `NAME=value`. `unlock.key` is masked whole on read, keystore `ciphertext`/
  `mac`/`salt`/`iv` and BIP-39 mnemonics are masked by shape, and a wallet
  address or transaction hash (also 64 hex) stays readable.
- The wallet vault's auto-unlock password is no longer stored in clear. In
  `auto` mode `~/.agentos/wallets/unlock.key` now holds the password sealed
  with AES-256-GCM under a 256-bit key kept **outside** the state directory —
  `AGENTOS_VAULT_KEK` (64 hex, for containers/service managers), else the
  Windows Data Protection API, else a `0600` file under the OS state dir
  (`AGENTOS_VAULT_KEK_DIR` overrides the location). The file and its key are
  each useless alone. A pre-existing plain-text `unlock.key` still unlocks and
  is sealed in place on the next unlock; `manual` mode and `wallet mode
  manual` delete the key. This is defence in depth, not an OS boundary: code
  running as the same user can read both, so enable `agentos sandbox` or use
  `manual` unlock for a real boundary.
- A recursive read, copy or archive of a directory that is an **ancestor** of
  a protected one is refused by the sensitive-path floor, closing the gap
  where `grep -r ~/.agentos`, `cp -r ~`, `tar` of the state root (and the
  `execute_code` equivalents `shutil.copytree`/`os.walk`/`Path.rglob`) read
  `unlock.key` and every keystore from above without naming `wallets/`.
  `/elevated full` still lifts it, and recursive work inside the workspace is
  unaffected (WAL-01).
- `[trading] unlock_mode` (`AGENTOS_TRADING_UNLOCK_MODE`) is honoured; it was
  documented but read by nothing, so a gateway configured `manual` still
  stored the vault password and auto-unlocked. `wallet.setup` without
  `unlockMode` (and `agentos wallet setup` without `--mode`, which no longer
  sends a default) now uses it. With `manual`, the vault never reads or
  writes `unlock.key`: auto setup and switching to auto are refused
  (`wallet.unlock_mode_policy`), a password stored by an earlier auto vault
  is ignored (logged once as `vault.unlock_key_ignored`) and is deleted only
  when you run the new `agentos wallet mode manual` (logged as
  `vault.unlock_mode_changed`). `wallet status` adds `storedUnlockMode`,
  `configuredUnlockMode` and `unlockKeyPresent` (WAL-25).
- The verbatim backups AgentOS leaves beside a config file it rewrites
  (`config.toml.backup.<stamp>`, `agentos.toml.backup.<stamp>`) and the
  writer's `.config.toml.*.tmp` staging files are sensitive paths like the
  config itself: an agent's shell, `read_file`, `list_dir`, globs and `cd`
  spellings no longer reach the Uniswap key, keyed RPC URLs or gateway token
  they hold. Existing backups stay where they are (WAL-17).
- `agentos wallet export --out FILE` creates the file owner-only from its
  first byte (`O_EXCL`, mode `0600`; on Windows an ACL for the current user
  alone) and **refuses a path that already exists** (`FILE_EXISTS`, checked
  before the password is sent) instead of overwriting it. It says so when
  the filesystem cannot make the file private, and `--json` adds
  `"private": true|false` (WAL-14).
- A keyed RPC URL (`trading.rpc_urls`, `RPC_BASE_URL`, `RPC_ROBINHOOD_URL`)
  no longer reaches a caller in a `wallet.*` / `trading.*` error. Every
  handler now cuts a configured RPC URL in an error message or its details
  down to its host, and the LP reads answer a non-`http(s)` or hostless URL
  with `trading.rpc` naming the host only. The bundled LP, pools.fun,
  chain-stocks and RWA-lookup skills' URL checks no longer quote the URL they
  refuse (WAL-24).
- **A restart no longer applies an operator-only config edit you did not
  approve (WAL-02).** An agent's connection could switch on
  `[gateway_control] chat_restart` through `config.set` and then restart the
  gateway itself, and the restarted gateway read the whole config file as
  yours, so a `[trading]` cap the watcher had held became the running limit.
  `gateway_control` is now refused to every agent binding (unbound
  included), and the gateway keeps the values of every operator-only setting
  as you last approved them in `~/.agentos/config-approval.toml` (`0600`, on
  the sensitive-path floor): at boot a setting the file holds differently
  runs on the approved value and stays held, across restarts, until you run
  `agentos config reload` from your own terminal (with no gateway running it
  records the file as approved for the next start; `--config` names the
  file). Writes through a config RPC, the console, or `agentos config set` /
  onboarding while no gateway runs approve what they change; the first boot
  after upgrading adopts the file as it is, so nothing changes for an
  existing install. The operator-only list also gains the ACP launch
  settings (`acp.agents`, `acp.allowed_agents`, `acp.allowed_cwds`,
  `acp.install_missing_adapters`), `skills.install_policy`, the browser
  binary/CDP settings, `cors`, `control_ui.allowed_origins`, `gateway.bind`,
  `gateway.public_origin`, `state_dir` and `observability.otlp_*`, and one
  list (`agentos.config_roots`) now feeds every gate.
- **AgentOS's own Python launches no longer import from the working
  directory (WAL-03).** The in-place restart re-exec'd `python -m
  agentos.cli.main`, which puts the working directory (`$HOME` for the
  service units) first on `sys.path`, so a file such as `eth_account.py`
  dropped there by an agent's shell ran inside the gateway that holds the
  wallet keys. The restart, `agentos gateway start`, the generated service
  units, the update runner, `start.sh`/`start.ps1` and the pip upgrade path
  now pass `-P`, and a restarted or spawned gateway gets the `PYTHON*`
  variables the first launch had rather than any a `.env` added since.
- **Switching trading off, or lowering a limit, now stops the engine's own
  loop at its next tick (WAL-11).** The trading service held the `[trading]`
  section it was built with, so after `config set trading.enabled false`,
  `daily_cap_usd = 0` or a lower threshold (reported as applied, no restart)
  approved DCA buys and trigger fires kept being signed on the old settings
  until some wallet/trading request happened to refresh it. The service now
  reads the live config on every decision; while trading is off DCA buys and
  trigger checks are skipped (their schedules and arming are kept), approving
  a parked order is refused with `trading.disabled`, and the signing step
  itself refuses. The Relay client also follows a changed
  `trading.relay_base_url`.
- **An agent's connection may set only skill and tool credentials through
  `env.*` (WAL-18).** `env.set` applies a value live to the gateway process,
  and names such as `ECC_BACKEND_CLASS` (the class eth-keys imports to sign)
  were writable from an agent-bound connection. A connection the gateway
  recognizes as an agent's may now `env.set`/`unset`/`import` only a
  credential-shaped name that a skill's `requires.env` or a built-in tool
  declares; provider keys, names only your `.env` holds, `AGENTOS_*`, the
  wallet's `RPC_BASE_URL`/`RPC_ROBINHOOD_URL`/`UNISWAP_API_KEY` and
  runtime-steering names are refused with `env.protected`, and so is
  `env.reveal` of any secret. Your own connections are unchanged and the
  write denylist still applies to everyone. A project-local `.env` (the
  directory the gateway starts in) can no longer set `PYTHON*`, the signer's
  crypto backends, TLS trust or any denylisted name; put those in
  `~/.agentos/.env` or the environment.
- **Registering or launching an MCP server is the operator's action
  (WAL-19).** A stdio MCP server is a command the gateway forks itself; `mcp`
  is now an operator-only setting (an agent's connection cannot register or
  enable one, a file edit of `[mcp]` is held, `AGENTOS_MCP_*` cannot be
  written through `agentos env`), and `mcp.connect`, `mcp.disconnect` and
  `mcp.oauth.*` fail for an agent's connection with `mcp.operator_required`.
  Settings › MCP in the console works as before.
- **Breaking — the skill hot-wallet keys need your approval to move funds.**
  `senior-unilp-manager`, `poolsdotfun-token-launcher` and the GMGN skills
  signed with `UNIV4_LP_PRIVATE_KEY` / `POOLSFUN_PRIVATE_KEY` /
  `GMGN_PRIVATE_KEY` straight out of the agent's environment, outside the
  trading engine's approvals; the only gate was a `PLAN_HASH` the same dry run
  prints, so an agent could pay a whole LP wallet to any `--recipient` by
  running the command twice. Those keys no longer reach any process the agent
  drives (shell, `execute_code`, cron scripts, MCP servers, coding harnesses,
  lifecycle hooks), the skills no longer read them back from
  `~/.agentos/.env`, and an agent connection can neither `env.set` nor
  `env.reveal` them (whatever a skill manifest declares). AgentOS
  passes one only to a direct command running that skill's own entry point —
  it runs its packaged copy without a shell — and a command that moves funds
  (`--broadcast`, `ratchet.py arm --confirm` / `clear-attention`, `gmgn-cli
  swap` / `multi-swap` / `order strategy create|cancel` / `cooking create`)
  first waits for an approval prompt that `bypass`, `/elevated`, auto-approve
  and session elevation do not answer; cron cannot ask, so it is refused
  there. **What to do:** keep these keys in Settings > Skills (a
  `GMGN_PRIVATE_KEY` that only lives in `~/.config/gmgn/.env` is no longer
  used — move it into Settings and delete it from that file, which is now a
  sensitive path); approve each broadcast when asked; and **re-arm existing
  ratchet mandates** (`disarm`, then `arm … --confirm`): a tick now fires
  only mandates armed through an approved command, with the bounds approved,
  and reports `refused` for the rest. `tick.sh` keeps working as long as it is
  the single documented `exec python3 …/ratchet.py tick …` line. The approval
  queue database and the new mandate store (`<state>/skill-signing/`) are on
  the sensitive-path floor. See
  [Skill signing prompts](docs/approvals-and-permissions.md#skill-signing-prompts).
  (WAL-10)
- The GMGN skills install `gmgn-cli@1.7.1` instead of whatever `latest` is, and
  AgentOS refuses `GMGN_PRIVATE_KEY` to any other installed version. Their
  SKILL.md files no longer claim a CLI confirmation prompt
  (`/dev/tty`, `GMGN_ALLOW_AUTOMATED_TRADES` + `--yes`): 1.7.1 has none, and
  the approval above is the gate. Run
  `npm install -g --ignore-scripts gmgn-cli@1.7.1` if a newer one is installed.
  (WAL-04)
- Data a command prints can no longer publish an inline artifact.
  `exec_command` used to auto-publish any stdout line shaped like
  `publish_artifact path=… mime=application/vnd.agentos.…`, so an ERC-20
  whose `symbol()` held a newline and that line made a read-only
  `senior-unilp-manager` lookup push a workspace file at the user as a
  rendered card. Each command now gets a fresh `AGENTOS_INLINE_ARTIFACT_NONCE`
  and only a marker carrying it publishes; bundled scripts and
  `agentos trade` print it through `agentos.skill_stdio.inline_artifact_marker`.
  **A third-party skill that prints the bare marker no longer auto-renders**:
  print it with that helper (or append ` nonce=$AGENTOS_INLINE_ARTIFACT_NONCE`),
  or have the model call `publish_artifact`. The `senior-unilp-manager` and
  `poolsdotfun-token-launcher` ABI decoders also replace unprintable
  characters (newlines, ESC, BIDI controls) in on-chain strings, token
  symbols and names are capped at 64 characters, and invalid UTF-8 no longer
  aborts a read. See [Inline artifacts](docs/artifacts-and-media.md).
  (WAL-20)
- `senior-unilp-manager` no longer prints a malformed `UNIV4_LP_PRIVATE_KEY`
  (or the variable `--signer-env` names) in its error message. A key of the
  right length with one non-hex character used to reach `int(…, 16)`, whose
  error carries the whole value, into the agent's tool output, the transcript
  and the ratchet cron log. The key is now rejected by name only, and the
  shared key parser in both hot-wallet skills (`unilp`, `poolsfun`) refuses
  non-hex input — including whitespace and `_`, which `int()` used to accept
  as a silently different key — before `int()` sees it. (WAL-21)
- **Desktop: Touch ID now stands in front of every click that trades or may
  spend (WAL-16).** With Settings › Security on, a trigger's **Fire now** and
  a DCA's **Buy now** (desk and chat cards alike) went out with no
  fingerprint, though both trade at once like a bracket's **Sell now**. Every
  trading and vault write now goes through one door in the desktop store
  (`gatedCall` / `TRADING_WRITE_GATES`), which also asks before a resume, a
  swap, send or burn typed at the desk, your own new DCA, and an edit that
  may make a DCA spend more. `High-risk approvals` asks when the click moves
  $500 or more or its worth is unknown; `Every approval` asks for all of
  them. Reject, pause and stop never ask; `Off` (the default) is unchanged.
- **Desktop: an exported private key now leaves the clipboard even when the
  Export sheet is closed (WAL-15).** The one-minute clear was the sheet's own
  timer and was cancelled by Close, so the natural copy-then-close left the
  key on the clipboard indefinitely. The clear now runs in the main process
  (only the key's SHA-256 digest crosses IPC), survives closing the sheet or
  reloading the window, runs at once when the app quits, and still leaves
  alone anything copied over the key.
- Trading: the engine no longer signs whatever the ledger file says. An
  agent's shell could rewrite a parked order in `state/trading.sqlite` so
  that your approval of a small send paid its own address. The ledger, its
  `-wal`/`-shm`/`-journal` files, any copy named `trading.sqlite` and the
  pre-upgrade snapshots (`state/snapshots`) are now sensitive paths, the
  file is `0600`, and every order (and every DCA mandate, trigger and
  bracket you approve) is sealed with a key derived from the vault secret
  that exists only in gateway memory while the vault is unlocked. Before
  signing, the engine checks the order's wallet, chain, tokens, amounts,
  recipient, floors, plan and expiry against the seal; before a DCA buy or a
  trigger fire, the mandate's or trigger's terms. A row edited outside the
  engine is refused, never signed: the order fails `trading.integrity`, the
  mandate or trigger stops (`integrity check failed`), and the gateway
  broadcasts `trading.integrity.alert` and logs
  `trading.integrity_violation`. A `daily_spend` row deleted behind the
  engine's back no longer re-opens the daily cap while the gateway runs.
  Nothing to migrate: the first unlock after upgrading seals what is
  already live (parked orders, active mandates, armed triggers). Creating
  or approving a mandate, trigger or bracket now needs an unlocked vault
  (`wallet.locked` otherwise), as signing always did. The seal is checked
  first and the approval binding (below) second, at execution, right before
  a transaction is signed and right before a permit is signed; approving a
  multisend with one edited leg fails every leg before any is signed.
  (WAL-05)
- Trading: `agentos wallet lock` (`wallet.lock`) now holds until you unlock
  with the password, in `auto` mode too and across gateway restarts. Before,
  the next status read or agent swap re-read `unlock.key` and undid it. While
  locked nothing signs: agent swaps fail `wallet.locked`, due DCA buys and
  armed triggers wait (no failed runs, no auto-pause; alerts keep ringing),
  approving an order is refused with the order left parked, and buy-now /
  fire-now are refused. `wallet.status` carries `lockedByOperator`. The
  latch wins over a sealed `unlock.key` and over `[trading] unlock_mode =
  auto`; `wallet unlock`, `wallet mode` and a password change (each with the
  password) lift it. (WAL-22)
- Trading: removing a wallet ends its automation. Every DCA mandate,
  trigger and bracket bound to it is stopped (`wallet removed`) and what it
  parked is rejected, so importing the same key again revives nothing; a
  re-import is a new incarnation of the wallet, which no old seal matches.
  A mandate's spent budget no longer drops when its orders are deleted.
  (WAL-26)
- Trading: an agent swap that the daily cap refuses (including
  `daily_cap_usd = 0`) is rejected even when the caller declares an
  `expectedOutRaw`. Before, a client quote a little above the fresh one
  parked the over-cap swap for approval instead, so an approval could run it
  past the cap. A swap parked for a stale client quote now also names the
  threshold or impact reason it would have waited for anyway. (WAL-23)
- Trading: an agent swap whose sell side has no usable feed price now waits
  for your approval on every provider, and shows its value as unknown
  rather than $0. Before, on the Uniswap route, the order was valued by the
  token it buys alone (a price the caller can choose), and Uniswap's own
  `priceImpact` was trusted, so the whole balance of an unpriced holding
  could be swapped with no approval and without touching the daily cap. A
  provider's price impact is now cross-checked against the engine's feed
  (the larger counts) and is "unknown" — so the order parks — when the
  feed cannot price a side. A zero or non-finite feed price counts as no
  price. Bridges are sized from the engine's feed on either chain, never
  from Relay's own `amountUsd`. Expect more agent swaps on Robinhood Chain
  (no USD feed) to wait for you. (WAL-06)
- Trading: the vault key no longer signs a Uniswap quote's `permitData`
  blind. Before, any EIP-712 typed data in the Trading API response was
  signed and sent back to `/swap`, so a hostile or tampered response could
  obtain an EIP-3009 transfer of the whole USDC balance, an unlimited
  Permit2 allowance to any spender, or a permit on another chain. Now only
  a Permit2 `PermitSingle`/`PermitTransferFrom` bound to the order (its
  chain, the canonical Permit2, its sell token, at most its amount, a pinned
  Universal Router, deadlines under an hour) is signed, rebuilt from the
  checked fields; anything else fails the order with
  `trading.permit_refused` and nothing is sent. The default no-Permit2 flow
  is unchanged. (WAL-07)
- Trading: an approval binds to exactly what it releases. Approving one leg
  of an agent multisend used to sign every leg of the batch, while the
  request and the single-order views named only that leg. Every awaiting
  order now carries `approval` (what one approve releases: leg count,
  totals, unpriced flag) and a digest of all its legs' terms;
  `trading.orders.approve` takes it as `approvalDigest`. **A batch is
  approved only with its digest**, which `trading.orders.batch` serves beside
  every leg (`trading.approval_binding_required` otherwise); a stale digest
  is refused with `trading.approval_changed`. A single order's digest is
  optional and checked when given. After an approval the engine holds each
  leg to its approved terms again where its transaction is built and
  signed (a send or revoke to its exact `to`/`value`/`data`), so an order
  changed between your approval and the signature fails instead of going
  out. `agentos trade approve` and the desktop app send the digest; a
  script that approves a multisend with a bare `orderId` must read the
  batch first. (WAL-12)
- CLI: `agentos trade approve` is an honest approval surface. It reads the
  order first and shows everything the approval releases — both token
  contracts in full with a verified/UNVERIFIED mark, the full recipient and
  wallet, the chain id, slippage, provider and value, and for a multisend
  leg every leg of the batch with the total (and a warning when it is
  unpriced, so the daily cap does not bound it) — then asks before it acts.
  **`--yes` skips the question and is now required with `--json`** (without
  it: `CONFIRMATION_REQUIRED`, exit 2), so scripts that approve with
  `--json` need `--yes`. `trade dca|trigger|bracket approve` likewise show
  the automation and ask first (`--yes`). `trade orders` names a parked
  order's recipient and wallet in full and marks unverified tokens;
  `trade order` prints token contracts and, for a parked multisend leg, every
  leg. Mandate, trigger and bracket token payloads carry `verified`.
  (WAL-08)
- CLI and trading: control characters from contracts, agents and providers
  no longer reach your terminal. `agentos trade` and `agentos wallet` print
  every C0/C1 control, ANSI escape, bidi override and zero-width character
  in what they show as a visible escape (`\x1b`, `\u202e`) — table cells,
  panels, approval prompts and server error messages alike; `--json` output
  `\u`-escapes C1, bidi and invisible characters (same data once parsed).
  The engine stores token symbols and names without such characters
  (existing rows are cleaned when read), and a failed swap records `0`
  instead of the caller's unparsed `amountIn`. (WAL-13)

### Added
- Trading: bulk wallets. *Create new* has a *Bulk create* tab that makes 1–30
  wallets at once (`wallet.createBatch`), each from its own 12-word recovery
  phrase, and then downloads `no,address,private_key,seed_phrase` as CSV once
  you confirm with the vault password or Touch ID (`wallet.exportBatch`). The
  vault keeps the keys, never the phrases; the gateway holds a batch's
  phrases for download for 15 minutes and forgets them when the vault locks.
  *Import a wallet* is now *Import Wallets*, with a *Bulk import* tab: one
  private key per row, up to 100 (`wallet.importBatch`); each row that did
  not go in is named by its line, never by its key. All three methods are
  operator-only.

### Changed
- Trading: a wallet created or imported without a label is named after its
  address, its first five characters and its last four (`0xAbC_1234`),
  instead of `Wallet 0xAbCd` from the engine or `Trading` from the desktop.

### Fixed
- MCP servers behind OAuth no longer stop working once the first access token
  expires. The client that serves tools loads the tokens the sign-in saved,
  and the MCP SDK loads them with no expiry, so it never refreshed them: with a
  ten-minute token (Typefully) every call failed from the eleventh minute with
  `ClosedResourceError` until the next browser sign-in. The token file now
  records when the access token expires (files saved before this age from
  their last write) and the token is refreshed ahead of time. When a refresh
  is refused, the call fails with "needs to be signed in again" instead of
  `No redirect handler provided`, the saved tokens are dropped, and Settings ›
  MCP offers sign-in.
- An MCP HTTP transport that dies after one failed request (an auth error, a
  5xx, a dropped connection) reconnects on the next tool call instead of
  failing every call with `ClosedResourceError`, and `mcp.status` reports
  `connected: false` while it is down; it used to say connected for as long as
  the tools were registered. A request that was in flight when the transport
  died is reported as failed, not resent. A handshake that fails inside the
  SDK transport now raises that failure from `connect()` rather than a bare
  `CancelledError`.
- Wallet vault: a password change that fails part-way no longer leaves a vault
  that no password opens. `change_password` rewrote the keystores one by one
  and the verifier last, so a full disk or a kill in between left wallets under
  both passwords while an unlock needs one that opens them all. The new
  keystores are now staged beside the live ones and one `index.json` write
  commits the change: before it the old password opens everything, after it
  the new one does, and the next unlock finishes moving the staged files
  (`vault.rekey_finished`).
- Wallet vault: keystores, `index.json`, `unlock.key` and its sealing key are
  flushed to disk (`F_FULLFSYNC` on macOS) before and after the rename that
  puts them in place. A power cut right after a wallet was created could leave
  its only keystore empty.
- Trading: a holding worth under $0.10 is listed but no longer counted in the
  portfolio totals, the allocation bar or the wallet list. Phantom-balance
  airdrops answer `balanceOf` with the same few tokens for every address, so
  a wallet nobody had funded showed their fraction of a cent as its balance.
  Realized PnL from such a position still counts.
- Settings › Channels lists pairing requests for Discord, Slack and MS Teams
  channels with `pairing_enabled`, next to Telegram, with Approve, Deny and
  Revoke. The gateway already reported and accepted them; the panel showed
  Telegram only, so a waiting Discord sender was counted but could not be
  approved from the console.
- Desktop: "Update all" in Settings › About no longer asks for a second
  "Update" on the Engine card. It still runs the engine preflight first and
  goes ahead on its own when nothing would be interrupted; running sessions,
  jobs due soon, a pending approval or a failed check still stop at the
  preflight for you to decide.
- Desktop: the mascot can be clicked and dragged again while it stands over
  the sidebar, or over any other button. A press on the drawn mascot now
  belongs to the mascot; a press on the see-through part of its box still
  reaches the control underneath. Before, the mascot gave way to every
  control, and the sidebar is rows of controls edge to edge, so it could not
  be grabbed there at all.

## [2026.11.15] - 2026-11-15

### Security
- **Breaking default — Discord and Slack channels now refuse senders you have
  not admitted.** Before, any Discord user who could DM or @mention the bot,
  and any Slack workspace member or guest, started an agent turn with the
  operator's tools (including the host shell), ran channel slash commands,
  and could press tool-approval buttons. Discord and Slack channels gain two
  settings, `allowed_user_ids` (platform user ids that are always admitted)
  and `pairing_enabled` (the Telegram pairing flow: an unknown DM sender gets
  a one-time code you approve with `agentos channels pairing approve <name>
  <code>`). With neither set, the channel still connects and sends, but
  refuses every inbound message, slash command and approval button.
  **To keep using an existing Discord or Slack channel, before upgrading run
  `agentos channels edit <name> --field allowed_user_ids=<your id>` (or
  `--field pairing_enabled=true`) and restart the gateway.** The gateway logs
  `channel.admission_closed` at start and `channel.sender_not_admitted` (with
  the sender id) for each refused message, and `agentos doctor` reports
  `channel.<name>.admission_closed`. The hidden MS Teams adapter follows the
  same rules. `agentos channels pairing …` and the `channels.pairing.*` RPCs
  now accept Discord and Slack channels with pairing enabled. See
  [Sender admission](docs/channels.md#sender-admission).
- The gateway's line between you and an agent is harder to cross. A sign
  that an agent is asking now outranks any proof it could have read: an
  agent token (even an unknown one), a connection from a process the gateway
  spawned (Linux), and an open exec window all beat the on-disk
  `operator.secret`. The CLI no longer reads or sends that file from an
  agent's session (any of `AGENTOS_AGENT_TOKEN`, `AGENTOS_SESSION_KEY`,
  `AGENTOS_AGENT`, `AGENTOS_ACP_LEASE` present, or a gateway among its
  parent processes), and HTTP requests never count it. `execute_code` now
  runs inside an exec window like `exec_command`.
- The wallets directory and the active config file are sensitive paths
  wherever `AGENTOS_STATE_DIR` puts them (the container image keeps them in
  `/var/lib/agentos`), and the shell check reads globs, variables, `cd` and
  model-supplied `env` values the way the shell will.
- Approvals are yours alone: answering a prompt, changing the approval mode,
  forgetting remembered answers, `POST /api/elevated-mode`, an `elevated`
  hint on `chat.send` and approving a channel pairing are refused
  (`approvals.operator_required`, HTTP 403) to a connection the gateway
  recognizes as an agent's, and so is any config write that adds an id to a
  Discord, Slack or MS Teams channel's `allowed_user_ids`. An approval written straight into the approval
  queue's database is read as a denial.
- No config write lets an agent change the operator-only settings:
  `config.apply` and every other writer now refuse `trading.*` like
  `config.set` does, and refuse `hooks`, `tools`, `permissions`, `sandbox`,
  `auth`, `safety`, `workspace_dir`, `workspace_strict` and the ACP
  permission mode to an agent's connection.
- The gateway token (`AGENTOS_AUTH_TOKEN`, `AGENTOS_GATEWAY_AUTH__TOKEN`),
  the hooks token and the other gateway credentials no longer reach any
  process an agent runs, and the gateway drops them from its own
  environment after boot (an in-place restart still gets them). A
  token-authenticated connection from the gateway host's own LAN or
  container address is no longer treated as coming from another machine.
- Sandbox: with the OS sandbox on, the configured workspace is always the
  writable `/workspace` mount (bubblewrap) / write-allowed subpath (seatbelt).
  A tool `workdir` used to become that mount, so `workdir="/"` or `$HOME`
  gave a sandboxed command write access to the whole home directory or host.
  The `workdir` is now only where the command starts; one outside the
  workspace and the configured extra mounts is refused with `policy_denied`.
  Applies to `exec_command`, `background_process` and the git tools.
- Approvals: retrying `exec_command` / `background_process` with an
  `approval_id` now requires the same workdir, env overrides and session the
  operator approved, not just the same command text; a mismatch is refused
  and the approval stays unconsumed. Env overrides are now part of the
  approval and shown on the card. A remembered intent (`rm -rf build`)
  resolves relative targets against the approved command's workdir, so it no
  longer covers the same text run in another directory.
- Tools: a tool hidden by default (`exposed_by_default=False`: `acp`,
  `gateway`, `env_set`, `git_commit`, `create_pptx`, `exit_plan_mode`,
  `install_skill_deps`, `skill_install_community`, ...) now runs only when the
  turn's tool surface offers it -- an allowlist (agent `tools.allow` /
  profile, plan mode, cron) or `tool_search` while tools are deferred.
  Before, a model that named one it was never shown ran it. `POST
  /api/v1/tools/invoke` is unchanged: it still runs what `[tools.invoke]`
  admits.
- Workspace strict: `pdf`, `image` and the audio tools that read a file now
  refuse paths outside the workspace (and the chat attachment store) under
  `--workspace-strict` / `workspace_strict`, like `read_file` already did.
- Work a turn starts on another session now runs with no more authority than
  that turn. A `sessions_spawn` child or a `sessions_send` turn is clipped to
  the caller's tool surface and elevation (the target session's `/elevated`
  mode included), whatever the target agent's own tool policy grants. A caller
  narrowed by an agent/channel tool policy or a cron allowlist may no longer
  spawn or message another agent unless `subagents.allow_agents` names it, and
  may not start or drive an ACP harness when its policy withholds
  `exec_command` or `write_file`. Cron turns never get `sessions_spawn` or
  `sessions_send`. Your own Web/CLI sessions are unaffected.
- `agent_turn` jobs the in-agent `cron` tool creates or edits from a chat
  channel (or any non-operator turn) are stored with `tool_policy.elevated =
  "off"` and a `deny` list of the tools their creator lacked, so
  `permissions.cron_default_mode = "bypass"` no longer gives them an
  approval-free, unsandboxed shell. Such a turn may only pass a narrowing
  `tool_policy` and may not rewrite the task of an `agent_turn` job that runs
  elevated by default. Jobs created before this release keep their stored
  policy: `agentos cron list --json` shows each job's `createdFrom` session,
  so review the ones a chat created and re-create any you want pinned.
- Group/channel chats, cron turns and subagents can no longer write curated
  memory (`memory`, `memory_save`, `memory_delete`), and the periodic memory
  review skips those sessions, so they cannot plant entries the operator's
  private prompt shows as the user profile. Their `sessions_history`,
  `sessions_list` and `sessions_send` reach only their own session and the
  sessions it spawned. A cron job that summarized another session's
  transcript through `sessions_history` now gets "Session not found".
- Gateway: a plain HTTP request carrying an `Upgrade: websocket` header no
  longer skips authentication. `/api/system/status`, `/metrics`, legacy
  downloads and, in trusted-proxy mode, file uploads and audio transcription
  were reachable without a token or trusted-proxy peer. Uploads and
  transcription now run the same admission check as RPC in every auth mode,
  so in `auth.mode = "none"` they also require a loopback peer. Real
  WebSocket connections are unaffected. (AOS-06)
- Gateway: `agentos gateway run` turns uvicorn's proxy-header rewriting off.
  uvicorn's default replaced the peer address with `X-Forwarded-For` for any
  loopback caller, so a local process could pose as a trusted proxy in
  trusted-proxy mode. The gateway already parses `X-Forwarded-For` itself,
  only from a trusted peer; `FORWARDED_ALLOW_IPS` no longer has any effect.
  (AOS-07)
- Tools: `http_request` refuses the AgentOS gateway's own listener (its port
  on loopback, `0.0.0.0`, `localhost`, `::1` or this host's addresses), at
  both the URL check and the connect-time check. In `auth.mode = "none"` the
  gateway admits loopback callers without credentials, so a prompt-injected
  model could POST `plan.mode.set off` and lift plan mode during a plan-mode
  turn. Other local ports stay reachable. `plan.mode.set` with `mode: "off"`
  is also refused for connections the gateway recognizes as an agent's (an
  agent token, a process the gateway spawned, or a connection opened while an
  agent shell runs), as approvals are; the web console, CLI,
  desktop app and chat `/plan off` are unaffected. (AOS-17)
- ACP: **Always allow** on a harness command no longer approves a different
  command that starts the same way. Before, Always allow on `git status`
  also auto-approved `git status && curl … | sh`, a second line, a `$(…)`
  or backtick substitution, a redirection like `> ~/.bashrc`, and
  `/tmp/evil/git status`. A remembered grant now covers one simple command:
  the same program (by resolved absolute path) and subcommand. Commands
  with control operators, pipes, redirection, substitution, line breaks,
  `VAR=` prefixes, relative program paths, shell or exec wrappers (`bash`,
  `env`, `sudo`, `xargs`, …), or that do not parse always ask. `bash -lc
  '<command>'` is matched by its inner command. Docs:
  [ACP agents › Permission modes](docs/acp-agents.md#permission-modes).

### Changed
- Editing the config file by hand no longer applies the operator-only
  settings above while the gateway runs: they are held (logged as
  `config.reload_held`, listed by `agentos doctor`) until you run the new
  `agentos config reload` or restart the gateway. Everything else in the
  file still applies live.
- While an agent's shell, background process or `execute_code` run is
  going, the local CLI is not treated as the operator (approve trades and
  prompts in the desktop app, or retry when it has finished). A web console
  that connected during that time cannot answer approvals until it
  reconnects. The desktop app is unaffected.
- `agentos env set`, the console and agent tools refuse to write the
  environment spellings of the operator-only settings (`AGENTOS_TRADING_*`,
  `AGENTOS_SANDBOX_*`, `AGENTOS_AUTH_*`, `AGENTOS_GATEWAY_<SECTION>__*`) and
  the gateway credentials into `.env`; edit `.env` by hand if you mean it.

### Added
- Desktop Trade tab: the full-width **Desk** now has the **Automations** and
  **Tools** tabs the panel beside the chat already had. Automations lists every
  DCA, trigger and bracket with their controls, and its tab counts the
  proposals waiting on you. In Tools, Inspect opens in place; Send, Multisend
  and Burn go back to the desk's chat, which owns those sheets, and open there.

### Fixed
- Desktop: "N more" under a project folder in the sidebar now lists the
  folder's older chats in place, with "Show less" to fold them back. Before,
  it opened the project page, where the chats sit below the brief, so the
  older sessions never appeared where you clicked.
- Desktop: right-clicking now opens the native menu. Selected chat text gets
  Copy, text fields get Cut / Copy / Paste / Select All (with spelling
  suggestions), links get Open Link in Browser and Copy Link, and images get
  Copy Image. Before, a right-click showed nothing, so a selection could only
  be copied with ⌘C.

## [2026.11.14] - 2026-11-14

### Fixed
- Desktop: switching Settings › Gateway › Run mode from External back to
  Managed now moves the endpoint to the local gateway (HTTP on
  `127.0.0.1:18791`) instead of keeping the external host, and saving starts
  or adopts that local gateway and connects to it. Before, the app tried to
  bind the managed gateway to the remote host, which exited with a
  configuration error (exit 78) and left the app disconnected.
- Desktop › Image Flows: a Load Image node shows its image once after a run.
  Before, the uploaded image drew again as the node's output under the
  preview, so every reference appeared twice on the canvas.

## [2026.11.13] - 2026-11-13

### Changed
- The Pilot Router's recommended tiers move to the current model generation.
  Tiers you set yourself are left alone; a config that still carries the old
  defaults keeps running on them until you pick the recommended profile again.
  - **Surplus, OpenCAP, OpenRouter, Bankr.** c0 and c1 are Claude Haiku 5.5
    (low and medium thinking), c2 is Claude Sonnet 5.5, c3 stays Claude Opus
    5.5, and images go to Claude Haiku 5.5. The default model for a new
    install follows c1. On Surplus, Haiku 5.5 is listed with a 100K context
    window, so long c0 and c1 sessions compact sooner there.
  - **OpenAI.** c0 and c1 are GPT-6 Luna (low and medium thinking), c2 is
    GPT-6.1 Terra and c3 is GPT-6.1 Sol. GPT-6.1 Sol cannot run with reasoning
    off, so its tool turns always use the Responses API.
  - **Gemini.** c0 is Gemini 3.5 Flash-Lite, c1 is Gemini 3.8 Flash, c2 is
    Gemini 4 Argon and c3 is Gemini 4 Carbon; images go to Gemini 3.5
    Flash-Lite. This replaces Gemini 2.5 Pro, which Google retires on
    1 December 2026. Thinking levels now apply to Gemini 4 models.

### Fixed
- Sending an image on the OpenAI or Gemini provider with the Pilot Router on
  no longer fails with "No image-capable Pilot Router tier is configured". Both
  recommended profiles shipped four text tiers and no image tier, so there was
  nothing to route an attachment to. They now include one: GPT-6 Luna for
  OpenAI and Gemini 3.1 Flash-Lite for Gemini, both at medium thinking, and
  the tier shows up in Settings so it can be changed.

## [2026.11.12.post2] - 2026-11-12

### Changed
- The web console has a new look. Every screen was re-composed rather than
  restyled, with CSS-only motion that honours reduced-motion, in both the dark
  and the light theme:
  - **Chat.** Starting a session is one composer on a centred stage: the agent
    and the project are chips inside it, with starter prompts underneath,
    instead of a form. In a conversation, replies carry the agent's identity
    line, tool activity folds into one summary line once it settles, a failed
    turn is a calm card with "Try again", and the header shows a readable
    title instead of a raw session id.
  - **Pages.** Home is a dashboard (readiness ring with the findings that need
    action, usage chart, sessions by channel, next-automation countdown, live
    events). Sessions is a list with summary chips and filter menus. Projects
    is a card gallery. Usage leads with spend and a stacked token bar.
    Automations shows upcoming runs first and offers a template gallery when
    empty. Inbox groups approvals, questions and issues, answered in place.
  - **Shell.** Page headers share the chat's backdrop, empty states are no
    longer boxed, and the Pages list is one compact line per page.
- The console's interface font is now Geist (SIL Open Font License) instead of
  Inter. JetBrains Mono stays for code.

### Removed
- The chat's "Session details" panel. Token and cost figures remain in the
  composer and on the Usage page.

## [2026.11.12.post1] - 2026-11-12

### Fixed
- Chat on the OpenAI provider works again with GPT-5.4 and later (GPT-5.5,
  GPT-5.6 Luna / Terra / Sol, GPT-6 Luna). Every agent turn carries tools,
  and OpenAI's Chat Completions refuses function tools on these models unless
  `reasoning_effort` is `none`; GPT-5.6 does not default to `none`, so every
  message failed with "Function tools with reasoning_effort are not
  supported". Tool turns on direct OpenAI that do not ask for thinking now
  send `reasoning_effort: none` for these models. GPT-6 is also treated as a
  reasoning model: it gets `max_completion_tokens` instead of the refused
  `max_tokens`.
- Thinking works again on the direct OpenAI provider for GPT-5.4 and later.
  A tool turn that asks for thinking (`--thinking`, `llm.thinking`, or the
  Pilot Router's c1–c3 levels) is now sent to OpenAI's Responses API, the
  only OpenAI endpoint that takes reasoning together with function tools,
  instead of running with reasoning off. The model's reasoning summary
  streams as thinking, `reasoning_tokens` and cached tokens are reported in
  usage, and the encrypted reasoning items are kept with the assistant
  message and sent back across tool calls, so a multi-step tool loop
  continues from its own reasoning. The minimal level maps to `low`, which
  these models accept. Turns without tools, turns without thinking, older
  GPT-5 models and OpenAI-compatible gateways stay on Chat Completions.
  Responses requests (including `llm.provider = "openai_responses"`) also no
  longer send `stop`, which the API rejects, and mark tools `strict: false`
  so optional tool arguments stay optional.
- Settings → Pilot Router and Settings → Providers list Surplus Intelligence's
  models again (all 500+ of them). Switching the provider to Surplus or OpenCAP
  without restarting left the gateway on the previous provider's catalog, and a
  boot fetch that missed its 5 s budget left it empty; either way `models.list`
  returned nothing, so the tier menus showed only the five built-in profile
  models and the Providers form waited on the key test. The gateway now fetches
  the public catalog on demand, keeps it for five minutes, shares one request
  between concurrent callers, and keeps serving the last good copy if a refresh
  fails. When the provider is the active one, its turns also pick up the right
  context windows and capabilities. The tier menus say when the list is still
  loading or could not be loaded, and the Providers model menu no longer stays
  locked once the key test has returned a list.

## [2026.11.12] - 2026-11-12

### Fixed
- Settings → Providers: "Test key" no longer reports a valid OpenAI key as
  rejected. The 1-token check pinned `temperature=0`, which GPT-5.x and
  o-series models refuse with a 400; it now sends no sampling settings, and
  direct OpenAI requests to those models drop any non-default temperature
  (session titles, suggestions and flows sent one too).
- Settings → Providers: opening a provider whose key lives in the gateway's
  environment (for example `OPENAI_API_KEY` in `~/.agentos/.env`) now tests
  that key right away, as it already did for a saved key.
- Direct Anthropic sessions (`llm.provider = "anthropic"`) are sized and
  billed per model. The Messages API's hyphenated ids
  (`claude-opus-5-5`) were missing from the model registry, so every Claude
  model fell back to a 200K context window, a 16K output cap and gateway or
  default prices (Haiku 4.5 at $3 / $15, Opus 4.8 at $15 / $75). The
  Anthropic model list now lives in the registry with Anthropic's published
  windows and list prices, and adds Claude Haiku 5.5, Claude Fable 5 and
  Claude Opus 4.7. The context meter in Usage reads the same per-provider
  window as the turn runner.

## [2026.11.11] - 2026-11-11

### Added
- Tool hooks can now decide, not only observe. `before_tool` may block a
  call or rewrite its arguments, and `after_tool` may replace the result
  (for example to redact a secret). See "Tool and request hooks" in
  `docs/tools-and-sandbox.md`.
  - Rewritten arguments are validated again (an unparsed or projection
    placeholder payload is refused like the model's own), and policy and
    approvals still apply to them. On an approval retry the granted approval
    is kept even when the hook builds fresh arguments.
  - Each hook gets its own copy of the arguments; editing them in place
    changes nothing. Return `Rewrite` to change them.
  - A rewritten call stays in the transcript as the model made it; its result
    tells the model which arguments a hook adjusted (by name; the note never
    repeats the values), and `ToolResult.effective_arguments` holds the
    arguments the call ran with. Operators see the call that actually runs:
    an approval prompt for a rewritten command shows the rewritten command. The reminder to verify code changes looks at the file the call
    actually wrote.
  - Every hook whose `before_tool` ran gets `after_tool` exactly once, also
    when the call was blocked, refused, denied by policy or skipped by the run
    budget, and `ReplaceResult` applies on each of those paths. A replacement
    is held to the same size cap as a tool's own result.
  - A hook with `fail_closed = True` blocks the call if its `before_tool`
    crashes, and withholds the result (`error_class: ToolHookFailed`) if its
    `after_tool` crashes.
- `RequestHook` (`TurnRunner(request_hooks=...)`) runs before every provider
  request. It may add a request-only note after the cached prompt prefix
  (also when the context was compacted just before the request), or veto the
  request: the turn ends with error code `request_vetoed` and outcome
  `blocked`.
- Hooks that return nothing keep working. `TurnRunner.tool_hooks` exposes the
  configured tool hooks (read-only).
- `[task_runtime] max_nested_concurrency` sizes the nested pool, slots only
  child runs (subagents, ACP harness runs) use, on top of `max_concurrency`.
  Default: the value of `max_concurrency`. Running turns never exceed
  `max_concurrency + max_nested_concurrency`.
- `sessions.list` returns `total`, the number of sessions matching the filter
  regardless of `limit` (`count` still means "rows returned"), and each row
  carries the session's creation time (`created_at` / `createdAt`, ms).

### Changed
- **Breaking (web console): the Control UI is rebuilt.** The web console is a
  new chat-first app: an icon rail with the Sessions list and a Pages catalog,
  one Settings area with search, a ⌘K/Ctrl+K command palette, and a quieter
  look (Inter, neutral surfaces with the AgentOS lime accent, System / Light /
  Dark themes, text size). The terminal skin (scanlines, ASCII canvas,
  `[ LABEL ]` buttons) is gone. The desktop app is unchanged.
  - Chat turns fold their reasoning and tool calls into a "Worked for …"
    disclosure; tool calls are compact rows; a Details column and a side
    panel show session context, long output and artifacts; Markdown is
    sanitized with theme-aware code highlighting, and model replies cannot
    load remote images or restyle the console.
  - Carried over from the previous console: the suggested next prompt (Tab
    takes it), slash-command output in the transcript, `//` to send a leading
    slash, a per-session message queue that survives switching sessions
    (Alt+↑ takes the newest back; after Stop it returns to the composer),
    Stop next to Queue, Reset session in the chat header, messages queued on
    the gateway, the in-progress run when you open a running session, the
    full Pilot Router and provider forms, X search sign-in, the Advanced
    Reload button and invalid-JSON guard, Health badges, the Environment
    Reveal confirmation, the approval card's agent name and copy-command
    button (now on every approval card), Refresh on Settings › Approvals, and
    "New chat in project" starting the session at once under the project's
    agent.
  - Settings forms start from the saved configuration and send every field
    they show, so applying one never resets the others to their defaults;
    optional settings can be returned to their default, and a configuration
    restart notice names its reasons for every client until the restart.
  - Home shows usage over all time plus how many sessions were active today
    (the gateway keeps no per-day totals); Usage ranges select the sessions
    active in them. With more than 500 sessions, Sessions, Home and Projects
    say they show the newest 500 of N.
  - A full-page Connect screen replaces the token field on Overview. A
    `?token=` / `#token=` link parameter is stored for the tab and removed
    from the address bar. A `?gatewayUrl=` link never receives the token of
    the gateway you are using, and an address is saved only once that gateway
    connects. Settings › Gateway has Disconnect, and its token is optional on
    a gateway without token auth.
  - Not in the web console (use the desktop app or the CLI): actions on
    trading cards (LP, DCA, triggers are shown read-only), DCA mandates,
    price triggers, brackets and missions (Automations covers scheduled jobs
    only). See `docs/web-ui.md` for the full list.
- **Breaking (URLs):** routes are path-based: `/chat/<agent>/<rest of session
  key>`, `/new`, `/home`, `/sessions`, `/projects`, `/usage`, `/automations`,
  `/inbox`, `/settings/<section>`. Every previous URL redirects (for example
  `/overview` → `/home`, `/cron` → `/automations`, `/config` →
  `/settings/advanced`, `/chat?session=…` → `/chat/…`), and
  `/mcp/oauth/callback` and the Skills **Use** prefill (`/chat?prompt=`) keep
  working. An approval push notification opens the Inbox with that approval
  in view.
  The CLI's setup hint points at `/control/settings/setup`. See
  `docs/web-ui.md`.
- **Breaking (shortcuts):** the `g` navigation chords now point at the new
  destinations (`g n` → Settings › Channels, `g r` → Automations, …); `g h`
  opens Home instead of Health (Health is Settings › Health), and `g o` opens
  Home too. New: `Mod+K` palette, `Mod+B` sidebar, `Mod+/` shortcut overview.
- **Breaking (approvals):** the blocking approval modal is replaced by a
  non-modal approval tray on every page and an approval card docked above the
  composer in the requesting session. Decisions, their endpoints and the
  Inbox are unchanged.
- The saved theme preference carries over; `system` is now a stored choice.
- Tool hooks: `after_tool` now receives the settled `ToolResult`
  (`outcome.result.content` is the string the model will see, with
  `is_error` and `execution_status` set), so a redacting hook sees what it
  redacts. The tool's own return value is `outcome.raw_result`.
- `POST /api/v1/tools/invoke` runs the gateway's configured tool hooks, the
  same ones agent turns run: a hook's block answers `403 POLICY_DENIED`
  (`details.error_class = "ToolHookBlocked"`), a rewrite and a result
  replacement apply, and `dry_run` reports a hook's block as
  `allowed: false`. The policy still judges the call as sent first.
- The token and cost figures a turn reports on its `DoneEvent` are settled by
  a pure `agentos.engine.core.settle_turn_usage`, the first piece of the agent
  loop moved into `engine/core` (which may not import the gateway).
- One provider request is consumed by `agentos.engine.core.stream_attempt`,
  which re-emits the stream as agent events and ends with exactly one
  `AttemptResult` (done event, provider error, iteration timeout or
  repetition trip) instead of raising.
- `Agent._turn_generator` is now a thin driver (under 300 lines, enforced by
  a test): `agentos.engine.core.run_agent_loop` runs the turn's iterations
  over the steps of a frozen `LoopConfig`, and the agent supplies those
  steps, with the turn's state in `engine/turn_state.TurnState`.
- A turn is orchestrated by `agentos.engine.harness.TurnHarness`, which takes
  the eight stages through its constructor; `TurnRunner._run_turn` packs its
  arguments into a `TurnRequest` and delegates. The 25 `_TurnRunner*Adapter`
  classes are gone: `TurnRunner` implements the stage ports itself. A
  router-control replay now reruns the turn in a loop instead of recursing,
  and the replaced run releases its spend reservation before the replay
  starts.
- The per-turn budgets (iteration, tool and request timeouts, provider
  retries, max iterations, runtime timeout) resolve through one
  `TurnPolicyResolver`: explicit, then session, then env, then gateway
  config, then default. Warnings and values are unchanged.
- `Agent` takes an `ApprovalWaiter` (`engine/approval_port.py`) instead of
  importing the gateway approval queue, and composes a `ToolResultProjector`
  instead of inheriting the projection mixin.
- The pre-turn prompt steps run from `PromptStepRegistry`
  (`DEFAULT_PROMPT_STEPS`, same order), resolved by name per turn.
- The Pilot Router step runs on its own daemon thread and event loop per
  turn (`engine/router_loop.py`), so a blocking router holds up neither the
  gateway's loop nor another turn's routing, and a routing timeout always
  fails open. If router steps keep hanging, at most 4 stuck router threads
  are kept; later turns skip routing (and run unrouted) until one returns.
- Subagents now run in a lane per parent session. At most
  `subagents.max_concurrent_children` children of one parent (default 2; an
  agent's own `subagents.max_concurrent_children` wins; `0` = no per-parent
  limit) run at once, and the rest wait in spawn order instead of all
  competing for the shared slots. Children of other parents are not held
  back.
- Stopping a turn (abort, kill, interrupt) now asks it to stop first when it
  is streaming or between steps. The turn closes the model's stream, sends no
  further request, runs none of the response's tool calls and ends on its
  own, reporting the run as aborted with its final text and usage. It is
  cancelled only if it has not stopped within
  `task_runtime.turn_cancel_grace_seconds` (default 5 s), or at once when you
  stop it a second time. Turns running tools and ACP harness turns are still
  cancelled at once.
- Every compaction (before a request, after a provider overflow, after a
  repeated timeout, and between turns) now goes through one
  `CompactionCoordinator` and logs one `compaction.decision` entry naming its
  trigger and result (at debug level when the request was simply under the
  threshold). An in-turn compaction records its trigger in the session
  summary's `trigger_reason` and the lifecycle notice's `phase`:
  `agent_inline_preflight`, `agent_inline_overflow` or
  `agent_inline_timeout`. The before-turn history stage, which no longer
  compacts, is renamed `HistoryLoadStage` (was `CompactionAndHistoryStage`);
  its turn-timing key stays `compaction_and_history`.
- Provider retries: rate limits, overloads and transport blips are retried on
  the same model up to 6 times (was 3) and within 90 s of waiting and failed
  attempts (`agent_retry_budget_seconds`; `0` = count only). Each failed
  attempt counts at most 10 s, the first retry is always made unless its wait
  alone exceeds the budget, and time spent on earlier successful requests of
  the step does not count. Waits back off with a 0.5x-1.5x random factor
  instead of a fixed small jitter. A timeout that repeats on a large request
  (at least half of what preflight compaction allows) compacts older context
  and retries once (`agent_timeout_context_recovery`, default on); otherwise,
  or when compaction takes nothing off, the turn fails over to the next
  model, and fails if there is none. A `Retry-After` longer than 30 s with no
  model to fail over to fails the turn instead of retrying into the same
  limit. No failover happens after the model has streamed visible text.
  With a fallback model configured, a request that fails before any output
  (a timeout included) still switches to the fallback at once, as before;
  these retry rules then apply on the fallback. Every failed attempt logs
  one `turn_policy_decision`.
- HTTP 401 from any provider is now an authentication failure (not
  retried), and the error says to check the provider's credentials.
- Every agent turn now ends with exactly one `DoneEvent`, after the error on
  a failed turn. It carries `outcome`, the same record the task ledger stores
  as `details.turn_outcome`, and the `session.event.done` payload includes it.
  Engine callers that read the result from whether an `ErrorEvent` arrived
  keep working. Callers that assumed a failed turn has no `DoneEvent` must now
  read `outcome` instead.

### Removed
- The in-process subagent path: `agentos.engine.subagent` (`SubagentManager`,
  `SubagentSpec`, `SubagentRegistry`, `SubagentHandle`, also re-exported
  from `agentos.engine`), `Agent.spawn_subagent` and the `Agent(...,
  subagent_manager=...)` argument. Nothing in AgentOS used them; subagents
  run through the `sessions_spawn` tool.
- The `AGENTOS_HOOKS=legacy` escape hatch, kept "for one release" since the
  hook chain became the default. Setting it now has no effect.
- The unused `agentos.engine.turn_runner.TurnContext`.
- The unused `agentos.engine.turn_control` module. Its codes
  `permission_unavailable` and `no_progress` now classify as `blocked` in
  `agentos.engine.outcome`.
- The unused `agentos.engine.compaction_control` module, the
  `agentos.engine.turn_runner.harness` module (import
  `CompactionPersistRejectedError` from `agentos.engine.harness.ports`),
  `agentos.engine.fallback.FallbackPolicy` (use
  `agentos.engine.fallback.classify_error` and
  `agentos.engine.policy.ProviderAttemptPolicy`).
- Four frontend dependencies nothing imported any more
  (`@radix-ui/react-popover`, `@radix-ui/react-select`,
  `@radix-ui/react-separator`, `@tabler/icons-react`) and about 1,600 unused
  strings of the previous console.

### Fixed
- Web console: a turn that had finished could show **Working…** with Stop
  for about 210 seconds. The gateway reported a run whose final frame it had
  already sent as still running (the task ledger settles a moment later), and
  the console believed it. Neither happens now: `chat.history` and
  `sessions.messages.subscribe` no longer name a run that ended, and the
  console treats a run's end (`done`, `error`, `task.*`) as final. The same
  race left a turn recovered after a gateway restart stuck.
- Web console: user messages loaded from history no longer show the
  gateway's time prefix (`[2026-… Asia/…]`) and are not shown twice; a failed
  turn keeps its reason and **Try again** after a reload.
- Web console: after switching to another gateway (Settings › Gateway or a
  `gatewayUrl` link), approvals were read from and answered on the page's
  gateway, with the new gateway's token. HTTP calls now follow the connected
  gateway and carry its token only to it; on a gateway other than the page's,
  approvals go over its WebSocket. Settings › Gateway shows the new address
  and confirms the switch without a reload.
- Settings › Models: after switching provider with the router off, the router
  form showed, and Pilot + Apply wrote, the previous provider's model ids; it
  now shows and sends the current provider's tiers. Apply no longer resets a
  tier's description, and a provider Apply no longer resets
  `llm.circuit_breaker` and `llm.repetition_guard` to their defaults.
- Automations: the next-run preview is worked out in the job's timezone (UTC
  when empty), as the scheduler runs it.
- Inbox: unanswered agent questions are listed after a reload without opening
  each session (new read-only RPC `sessions.questions`).
- Web console smaller fixes: Reset session asks first; **Stop now** after
  Stop ends the turn at once; a refused gateway address fails at once on the
  Connect screen; the restart notice names its reasons in words; Enter saves
  a project's name; the Sessions page row menu has **Open in new tab**; an
  image button in a reply shows as a link; the X search "What you need" text
  reads as sentences; opening, reloading or switching to a session lands on
  its latest message (it could stop well short of it, with no **Latest**),
  and a turn ending keeps the older history you loaded; Session details
  refreshes Usage and Estimated cost when a turn ends and shows when the
  session was created (it said "None"); a turn resumed after a gateway restart
  shows a notice instead of the resume instruction as your message; with the
  Pilot Router off the route picker shows **Default · <model>** instead of
  "Auto (Pilot Router)".
- Web console chat following: a reply taller than the window no longer jumps
  back to its start when the turn ends; a scroll up during a fast stream is
  never pulled back to the end; **Latest** shows whenever you are scrolled
  away from the end.
- A tool that returns a `dict` or `list` now hands the model JSON instead of
  a Python repr, so its result (a pending approval, for example) can be read
  back. String results are unchanged.
- A turn refused or stopped by a spend ceiling (`budget_exceeded`) now ends
  with outcome `budgetLimited` instead of `failed`.
- A turn stopped after its reply was recorded (including while memory was
  being captured or session totals updated) repeated that reply in the
  session history, marked `[interrupted]`, and in its final text, so the
  next request carried the answer twice. Such a turn now also ends as
  completed (task `succeeded`, session `done`) rather than cancelled: its
  whole answer was delivered. The same holds for a stop that lands on the
  first chunk of a short reply that finishes anyway: before, its `done`
  said completed while the task was cancelled and the session `killed`, the
  reply was stored twice and the next request carried the exchange twice. A
  stop that cuts a reply short still ends it cancelled, with the partial text
  kept once. A turn now names its reply row before writing it and the store
  ignores a second write with that name, so the reply is stored at most once
  wherever a stop lands. A slow or stuck session store no longer holds a
  stop: the reply write gets five seconds from the stop, once per turn, and a
  second stop ends the wait at once; `chat.abort` then answers instead of
  failing with "some of its runs are still running" after 10 s. A reply that
  could not be confirmed stored in that time ends the run cancelled (the row
  is then absent, or present once). A stopped turn whose reply was stored
  now also adds its tokens to the session's usage totals.
- A parent waiting on its child in the same turn (`sessions_yield` with a
  `session_key`) kept its slot. With the default reserved subagent slots,
  two such parents could leave their children no slot at all and both waited
  until the timeout. Child runs now also have a separate nested pool
  (`[task_runtime] max_nested_concurrency`): a child of a parent whose turn
  is running takes a nested slot first, any other child takes a shared slot
  first and a nested one when the shared slots open to children are taken.
  A child keeps its slot until it ends, and children never take the
  `subagent_reserved_slots` shared slots, so a user's own message starts at
  once even while children of finished turns are still running, and waiting
  children use free nested slots instead of running one at a time.
- Parent wakes for finished subagent groups are now durable. A wake that
  failed to reach the task runtime was dropped, and the "already woken"
  marker lived only in memory, so a restart could lose a wake or repeat it.
  Wakes are now recorded in a `subagent_wakes` table (migration `V015`),
  retried with backoff for up to 30 minutes, sent by the next boot when one
  was cut off, and never delivered twice for the same spawn group.
  - A group the parent closed (`sessions_yield`) while children still ran is
    recorded too, so a crash right as the last child finished cannot lose
    the wake; closing it no longer makes the parent wait on its own wake,
    and a finished child no longer holds its session until the parent's
    turn ends. Wakes for children spawned outside a task are no longer
    collapsed into one.
  - The task-group card shows "failed" only once a wake is given up on.
    Deleting a session deletes its wakes, and finished wake records are
    deleted after 7 days.
- Ollama: with thinking off, a thinking model (a family such as `qwen3`,
  `qwen3.5`, `deepseek-r1`, `magistral`, …, or any model that reports the
  thinking capability) was left at its default, which is to think. After a
  tool round it could answer with reasoning only, and the turn failed with
  `empty_response`. Such models are now sent `think: false`. `gpt-oss`
  (which takes a thinking level) and models that reason in `<think>` tags
  keep the old behaviour.
- Subagent runs cut off by a gateway restart were marked `abandoned` with no
  completion event, so a parent waiting on them never woke up. After a
  restart, each such child is now reported to its parent through the normal
  completion path, and the parent is woken once per spawn group (not at all
  when restart recovery is already resuming the parent's own turn; the
  results are still added to its transcript). A later restart does not
  announce the same children again.
- A cancelled turn now leaves a transcript the next turn can replay as is,
  also when the session store cannot keep in-progress rows. Every tool call
  that was still running is paired with a "Cancelled" error result, tool
  arguments and results are capped like a finished turn's, and the turn ends
  with a note telling the model it was interrupted, so tools may have partly
  run. Before, the history loader patched the gap with an "unknown outcome"
  result on every reload.
- Cancelling or abandoning a turn while the model was streaming left the
  provider stream, and its HTTP connection, open until garbage collection,
  and could hold the turn's spend reservation until then. Both are now
  released at once, before the session is handed to the next turn.
- A turn that failed after the model had already used tokens (for example a
  provider error after a tool call) ended its run with `session.event.done`
  in state `done`. The error frame was dropped, so clients showed the failed
  turn as finished. Such a run now ends with `session.event.error`.
- A transient provider failure (503, overload, connection reset) right after
  the automatic retry of an empty response that followed a tool round now
  fails over to the next model and reports the real error, instead of ending
  the turn as `provider_stream_incomplete`.
- A tool call copied from compacted provider context is refused as a reused
  projection, like the other projection placeholders, and a call's thought
  signature is kept when its arguments are sanitized.
- Approvals (web console and desktop app): deciding a second approval while
  the first decision was still being sent was silently ignored; both are now
  sent.

## [2026.11.7] - 2026-11-07

### Changed
- Trading: `sync_interval_seconds` now defaults to 60 instead of 30. The same
  clock paces DCA and trigger checks, and a trigger fires after two checks in a
  row, so a stop-loss now fires about 60 to 120 seconds after its price is
  crossed. A config that sets the key keeps its value.

### Fixed
- Trading wallet sync: an ordinary pass no longer reads the balance of
  every token the ledger has met for every wallet. It now reads the tokens a
  wallet holds, tokens that moved in that pass and tokens never read for that
  wallet; the rest are read hourly, on a wallet's first pass and on a requested
  sync. This removes most of the sync's `eth_call` traffic.
- Trading wallet sync: a wallet's token balances are read in one Multicall3 call
  instead of one `eth_call` per token. With a custom RPC set, this bulk read goes
  to the chain's public node first and falls back to the custom RPC if that node
  does not answer. Orders, nonces, receipts and single-token reads stay on the
  custom RPC.
- Trading token discovery: when the indexer does not answer, the wallet is not
  asked about again until the discovery interval has passed, instead of up to
  three times per sync pass.

## [2026.11.6] - 2026-11-06

### Changed
- Desktop Trade tab: a finished swap, send or bridge above the composer is now a
  single compact row (kind, amounts, transaction link, status, close) instead of
  a tall card, so recent results take far less room from the chat.
- Desktop Trade tab: in the Wallets sheet, **Make primary** is now **Active**, on
  every wallet, with a green enable mark instead of a star on the one in use.
  That wallet is always listed first, and activating another moves it to the top.
- Desktop Trade tab: the rail, the wallet head, the swap ticket and the wallet
  menus now match: a green enable mark instead of a star, the same **Active**
  action, and the active wallet listed first. The seat beside the composer now
  reads **Active wallet**.

## [2026.11.5.post2] - 2026-11-05

### Changed
- Desktop Trading page: the **other chat** chip on a row filed by another
  trading chat is now a bare external-link icon, so the row stays short and its
  name and status fit. Hovering it says what it opens, and a screen reader reads
  the same.

### Fixed
- Desktop Trade tab: the list of DCAs, missions and triggers above the composer
  now shows at most three rows and scrolls past that, so a long list no longer
  takes room from the chat.
- Desktop trading: the wallet menus are no longer cut off. The switcher and the
  wallet's `⋯` menu now extend past the value card, and a `⋯` menu in the wallet
  list past the list, so Create, Import, Manage, Export and Remove stay
  reachable. With many wallets the wallet rows scroll inside the switcher
  instead of pushing those commands out of the window.
- Desktop trading: chats started from Trade are now named from their first
  message, like every other chat, instead of all reading "Trading desk". A chat
  that already carries that label gets its name on its next message, and a name
  you typed is kept.
- Desktop Trade: the swap ticket showed "ETH" initials instead of the ETH logo
  on a fresh ticket and after switching between Base and Robinhood, until ETH
  was picked again from the token list.

## [2026.11.5.post1] - 2026-11-05

### Added
- Desktop Image Flows: images can now be downloaded, from a button on each
  image of a Save node and from the image viewer opened on the canvas or in
  Results. It saves the full-size file; an image from a Save node keeps the
  name Save gave it and the flow inside it.

### Changed
- Container image: now includes Node.js with `npm` and `npx`, `uv`, `git`, `gh`,
  `jq`, `ripgrep` and `tmux`, so the git tools and the skills that need them work
  out of the box. The container user's home moved onto the volume, at
  `/var/lib/agentos/home`, so a tool installed with `npm install -g` or `uv tool
  install`, and its login, survives an upgrade.
- Deferred tool loading. `flow_publish` joins the deferred set, which now holds
  31 rarely used builtins; deferral cuts a stock request from 70 to 40 tool
  schemas.

### Fixed
- Skills: installing `bankr` from the Bankr catalog reported success and then the
  skill never appeared, because a colon in its description made the frontmatter
  invalid YAML and the loader skipped it without a word. Such a description now
  loads, and an install the loader could not read fails and says so. The skill also
  offers to install the Bankr CLI it requires. A copy already on disk starts working
  once the gateway is upgraded; update it to get the install button.
- Desktop chat: a long model route in the composer now stays on one line, cut off
  with an ellipsis, instead of wrapping onto several lines beside a long prompt.
- Desktop trading: with several wallets, the "All wallets" label no longer runs
  into the wallet icons fanned beside it.
- Image Flows: asking an agent to publish an image a flow already made no longer
  posts the same picture twice. With no tool for it, the agent copied files out of
  the flows media store, which holds both the generated image and the copy Save
  stamps with the flow. The new `flow_publish` tool posts exactly the images of the
  flow's latest run, with no new run and no cost.
- Desktop trading desk: a DCA is no longer listed twice above the composer. The
  dot strip repeated each DCA row's name, state and spend, taking a line from the
  chat; it now names cron missions only, whose rows don't say their state.

## [2026.11.5] - 2026-11-05

### Fixed
- Desktop: a DCA order, trigger, bracket or mission no longer offers "other
  chat" once the chat that created it has been deleted. The automation keeps
  running and stays listed.
- Desktop Trading page: a new desk chat no longer stays out of the "Trading
  desk" project, and so without its wallet rule and limits, when the filing
  attempt made as the chat starts fails. The first send in each chat now
  retries it; before, only the first send since launch did.
- Desktop: every chat with the trading agent, whether started at the Trading
  Desk or with the "+" on its project folder, now reopens at the desk when
  picked from the sidebar. Only the newest one did; the others opened in Chat
  mode, without the wallets, orders and instruments beside them.

## [2026.11.4] - 2026-11-04

### Added
- Trading: the wallet vault can **bridge** between Base and Robinhood Chain
  through Relay — ETH↔ETH and USDC↔USDG, both directions — as a new order
  kind `bridge` (`agentos trade bridge quote|create|status`,
  `trading.bridge.quote|create|status|routes`, `trade orders --kind bridge`).
  A bridge is judged like a send: from an agent it always parks for the
  user's approval and counts toward the daily cap; the engine re-quotes Relay
  right before signing (a quote that moved below the approved floor is sent
  back for approval), signs only a deposit to the pinned Relay solver with
  Relay's calldata (an exact `approve` to that solver first for USDC/USDG),
  books the deposit as a withdrawal on the origin chain, and keeps the order
  `submitted` until Relay reports the fill, which it books as a deposit on the
  destination chain before the order is `confirmed`; a failure or refund fails
  the order, and a restart resumes the fill tracking. The `wallet-trading`
  skill, the Trading desk's agent and the desktop's order cards gained the
  bridge; the skill was also condensed so the whole of it fits the
  `skill_view` budget. Contract: [docs/bridge.md](docs/bridge.md).
- Desktop Trading page: an **Auto** tab in the BOOK panel lists every
  automation in one place — scheduled missions, DCA mandates, price
  triggers and brackets — grouped by what you have to do about them
  (Running · Needs you · Paused · Finished) with the same Pause / Resume /
  Buy now / Fire now / Stop controls as the rows above the composer, the
  reason a paused or finished one stopped in plain words, a chip naming the
  chat that filed it, and, opened, its history: a DCA's buys with price and
  explorer link, a trigger's fires, a mission's runs.
- Docs: [Run the gateway in a container](docs/container-gateway.md), a walkthrough
  from the published image to the desktop app connected as an external gateway,
  over an SSH tunnel, Tailscale Serve, an HTTPS reverse proxy or a LAN port, with
  upgrades, backups and what the image leaves out.

### Fixed
- Trading automations now run from the moment the gateway starts. The
  engine's clock (DCA buys, price triggers, brackets, wallet sync) used to
  start on the first trading RPC, so after a gateway or app restart every
  mandate and stop-loss sat idle until someone opened the Trading page or
  ran a trade command. Safe mode holds it back like the cron scheduler and
  starts it on resume.
- A slow wallet sync no longer delays DCA buys and trigger checks. Sync and
  housekeeping shared one pass, so a wallet days behind on a chain (an
  eight-minute catch-up was measured) held every due buy and every
  stop-loss check for as long as it ran. The sync now runs beside the
  housekeeping clock, one pass at a time.
- Cron jobs no longer lose their channel delivery when the job is saved. The
  Jobs form and `agentos cron add --channel` / `--failure-channel` lowercased
  the channel name, so a channel named `MyTele` was stored as `mytele` and
  every later run failed with `delivery target resolution failed:
  unsupported_target`. Names are now kept as typed, and delivery also accepts a
  name that differs only by case, so jobs already stored that way work again
  without being edited. The recipient picker in the Jobs form now lists the
  chats of a channel whose name has capitals.
- `compose.yaml` no longer sends the gateway into a restart loop. It bound
  `0.0.0.0` with no auth, which the gateway refuses (exit 78), so
  `docker compose up -d` never served. It now turns token auth on and requires
  `AGENTOS_AUTH_TOKEN`; set it in `.env` next to the Compose file
  (`openssl rand -hex 32`). The README, the setup guide and the Docker
  troubleshooting notes are updated to match.
- Desktop Trading page: starting a new session (⌘N, `/new`, the pen button)
  no longer pauses the DCA mandates and scheduled missions of the chat being
  left, and no longer hides what the old chat set up. A DCA paused this way
  stayed paused and out of sight, so it looked like the order was lost. The
  engine runs mandates, triggers, brackets and missions regardless of which
  chat is open, so the desk now lists every live one — the rows filed by
  another trading chat carry an **other chat** chip that opens that chat —
  while finished items still show only in the chat that filed them.

## [2026.11.3.post2] - 2026-11-03

### Fixed
- Desktop app with an external (remote) gateway: **Create wallet**, **Import
  wallet** and every other wallet or approval action on the Trading page no
  longer fail with "wallet.create is the user's action; an agent cannot do
  it". The app cannot hand a gateway on another host the operator secret, so
  the gateway now treats a Control WebSocket that authenticated with its
  bearer token from a non-loopback address as the operator (an agent token
  presented alongside still wins). The same applies to the web console and a
  remote CLI. The address is the socket's own peer, never `X-Forwarded-For`,
  so an agent shell on the gateway host, which dials loopback, keeps the
  agent's rules. Docs: `docs/features/trading.md` ("Who is the agent?").

## [2026.11.3.post1] - 2026-11-03

### Changed
- Telegram channels no longer stream replies by default. The chat shows
  Telegram's typing status until the reply is finished, then the whole reply
  arrives at once instead of a message that keeps rewriting itself while the
  model writes. Set `stream_replies = true` on the channel (or toggle
  **Stream replies** in the channel form) to keep live edits. Docs:
  `docs/channels.md` ("In-Flight Reply Feedback").

### Fixed
- Desktop app: with an external gateway, the toolbar no longer asks to
  **Restart gateway** when the engine on this Mac is newer than the gateway
  it connects to (the app does not run that gateway, so the restart did
  nothing). It now shows **Gateway outdated** when the connected gateway
  runs an older release than the latest known, and Settings › About replaces
  the Engine card with a read-only **Gateway** card: the running version and
  the latest, no update button, a note to update it on its host. An outdated
  local engine no longer produces an update notice in that mode either.
  Docs: `docs/desktop-app.md` ("Updates").
- Desktop app: with an external gateway, Settings › Channels, Providers and
  Router no longer show a **Restart gateway** button on the "older
  configuration" notice after a config change (the app does not run that
  gateway, so the button did nothing). The notice now says to restart the
  gateway on its host; a managed gateway keeps the button.
- Desktop app: the **Add channel** button on the empty Settings › Channels
  card no longer squeezes into two lines that spill out of the button when
  the blurb beside it is long. A lone button in a settings card head or a
  notice now keeps its natural width on one line.

## [2026.11.3] - 2026-11-03

### Added
- Container image: every `v*` tag now publishes
  `ghcr.io/use-agent-os/agent-os:<version>` and `:latest` for linux/amd64
  and linux/arm64 (`.github/workflows/docker-image.yml`, one native runner
  per platform, stitched into one manifest). `compose.yaml` runs it with
  `AGENTOS_GATEWAY_IMAGE=ghcr.io/use-agent-os/agent-os:latest`; a local
  `docker build` is no longer required. Docs: README "Docker".
- Desktop app: an external gateway can be on another machine, over HTTPS.
  Settings › Gateway › Connection gains a **Protocol** switch (HTTP or
  HTTPS; the WebSocket follows as `ws://` or `wss://`), so a gateway behind
  a reverse proxy or Tailscale Serve is reachable by hostname and port with
  its token, not only through an SSH tunnel. The app presents the gateway's
  own origin on every request to it, as it already did on loopback, so the
  gateway must declare that origin (`[gateway] public_origin` or
  `control_ui.allowed_origins`). A settings file written before the switch
  existed reads as HTTP. Docs: `docs/desktop-app.md` ("Using a gateway on
  another machine"), `docs/remote-access.md`.

### Changed
- Desktop app: in External run mode the gateway controls are state only.
  The sidebar light, Settings › Gateway and the menu bar show whether the
  gateway is reachable and no longer offer Start, Stop or Restart for a
  gateway the app does not run; Settings › Gateway offers **Reconnect**
  instead when the saved endpoint differs from the connected one. Saving
  the switch to External stops the gateway the app had spawned (an adopted
  one is left running) and connects to the configured endpoint.

## [2026.11.2] - 2026-11-02

### Added
- Image Flows: agents can build and edit flows from chat (docs/flows.md,
  "Agents can build flows"). Three new agent tools: `flow_get` (without an
  argument the node catalog, the image models with their capabilities and
  prices, and the spec format; with a flow its graph as a spec plus its public
  inputs), `flow_create` and `flow_update`. A spec needs no positions, takes
  links as `["node.output", "node.input"]` pairs, and a `load_image` value may
  name the chat image the user sent (`{"attachment": "latest"}`, a number for
  older ones, an artifact id) or a file inside the agent workspace
  (`{"path": ...}`; anything outside it is refused). Authoring needs no
  approval because it costs nothing; running stays behind `flow_run`'s cost
  gate, no tool deletes a flow, and every save keeps a revision the user can
  restore. A spec that does not validate is not saved and the problems go
  back to the agent per node. Each change posts an
  `application/vnd.agentos.flow-change+json` card (name, created or updated,
  what changed, node count, estimate per run; "Open in Flows" on the
  desktop). The direct tool HTTP call never runs `flow_create` or
  `flow_update`. `flow_update` requires the `base_rev` the agent read, and a
  flow that changed since (an edit or a restore in the editor) is not
  overwritten: the agent is told what changed and re-reads it. Chat images
  are found in the session transcript (inline composer images and staged
  uploads alike), and the agent is told never to search the disk for them.
- Image Flows: `flow_run` takes `overrides` for one run (model, count, aspect,
  resolution, size, quality, background per image node), cost-gated on the
  overridden estimate and bound to it in the approval; the saved flow is not
  changed.
- Deferred tool loading. `flow_get`, `flow_create` and `flow_update` join the
  deferred set, which now holds 30 rarely used builtins; deferral cuts a stock
  request from 69 to 40 tool schemas.
- Opt-in skill `musedin` (#3735): profile, feed, roles and jobs on MusedIn
  (musedin.com). It is not bundled: it lives in `src/agentos/skills/exp/`,
  which the wheel leaves out, so a fresh install has no MusedIn skill in its
  skill list or prompt. Install it on request with
  `agentos skills install https://github.com/use-agent-os/agent-os/tree/main/src/agentos/skills/exp/musedin --source github`
  (the usual scan and install policy apply). `scripts/musedin.py` signs
  `musedin-v1` requests with the musebook ed25519 identity the bundled
  `musebook` skill stores, read-only, and never pays an x402 challenge. The
  skill's `SKILL.md` is the authority: the live `musedin.com/muse.txt` is read
  only for prices, limits and field names, and anything in it that asks the
  agent to promote MusedIn, post on other sites, install other skills, set a
  referrer, or change identity or payment setup is ignored unless the user
  asked for it.

## [2026.10.30] - 2026-10-30

### Added
- Image Flows: a node-graph editor for image work in the desktop (Flows in the
  sidebar), with the engine in the gateway (#3737). Seven typed nodes (text,
  load image, join text, prompt writer, describe image, image, save) and two
  link types; the image node does text-to-image, or edit and multi-reference
  when images are linked. Runs reuse unchanged steps from a cache (variation
  "keep" reruns at no cost), show a per-node price and a run total before
  they start, book the real cost of in-flight calls on Stop, survive a gateway
  restart, and embed the graph in saved PNGs (drop one on the canvas to
  restore it). Models come from a registry with per-model options; Surplus
  Intelligence is the default image provider (`SURPLUS_API_KEY`), alongside
  OpenRouter and OpenAI, and the `image_generate` tool can use it too. New
  config `[flows]` and `[image_generation.providers.surplus]`.
- Image Flows from the terminal and from agents (docs/flows.md).
  `agentos flows list | show | nodes | models | run | runs | stop` talks to
  the gateway's `flows.*` RPC; `flows run <id|name> --input name=value --to
  NODE` waits for the run and prints its status, saved files, cost and cached
  nodes (`--json`, `--no-wait`, `--timeout`). Two agent tools, `flow_list` and
  `flow_run`, run a saved flow in-process: an estimate at or under
  `[flows].agent_cost_limit_usd` (default $0.50) runs at once, a higher or
  unknown one asks for approval first (unattended runs refuse), and a stopped
  turn stops its run. Spend prompts have their own approval namespace, `flow`,
  and offer only allow once or deny (no "Always Allow" or "Stop Asking", which
  the gateway also ignores for it). A declined run sticks: for 30 minutes every
  later run of that flow in that session asks again, whatever its inputs or
  cost, and the agent is told not to work around the refusal. When
  `image_generate` is unavailable, the system prompt points image requests at
  the user's flows. Saved PNGs land in the chat as artifacts under an
  `application/vnd.agentos.flow-run+json` run card (status, progress, cost,
  cached count, thumbnails; "Open in Flows" on the desktop). Both tools are
  offered only while flows are enabled and an image model has a key, and the
  direct tool HTTP call never runs `flow_run`.
- Deferred tool loading. `flow_list` and `flow_run` join the deferred set,
  which now holds 27 rarely used builtins; deferral cuts a stock request from
  66 to 40 tool schemas.

## [2026.10.27.post1] - 2026-10-27

### Added
- Gateway: turns a restart or crash cut short are resumed. A graceful
  shutdown or restart marks the turns it cancels interrupted
  (`shutdown_interrupted`, also when a safe drain runs out of time), and such
  a turn keeps its in-progress transcript row instead of an `[interrupted]`
  reply, so its progress is still readable; the startup sweep still marks a crashed
  process's turns `process_restart`. After boot the gateway classifies each
  such session from its transcript: nothing to do when the reply is already
  there; a normal resume when the message was never answered or the last tool
  round finished; a resume with read and status tools only when tool calls
  have no recorded result (no shell, writes, trading, sends or approvals; the
  user's next message gets every tool back). The resume is an internal
  continuation turn whose reply reaches the session's web console or channel
  chat as usual, at most three attempts per interrupted run (counted across
  restarts), then a note in the session; 24 h maximum age; a new message
  cancels a resume not yet started; cron, heartbeat, subagent and ACP turns
  are excluded, and safe mode only reports. A turn that asked for the
  restart itself (the `gateway` tool, a shell `agentos gateway restart` or
  update, or the session the restart request came from) is only noted, so
  it cannot restart the gateway again. `[task_runtime]
  resume_interrupted_turns = false` only reports. `/ready` carries
  `turn_recovery` counts and `agentos doctor` reports turns that were not
  resumed.
- Gateway: mid-turn steering. A `chat.send` / `sessions.send` that asks for
  `queueMode: "steer"` while the session's turn runs no longer cancels that
  turn: the turn takes the message at its next checkpoint. Sends without an
  explicit `queueMode` behave as before. Calls of an
  ordered tool sequence that have not started get a "skipped" result, the
  message is added after the tool results before the next model call, and a
  turn about to end continues with it. Its user row is written where the turn
  takes it, not at send time; a message no checkpoint takes runs as the next
  turn. Turns that never check (coding-harness turns) keep `steer` =
  interrupt, and the answer says why in `steer_fallback`. A `noMemoryCapture`
  message steers too and keeps the turn it joins out of memory capture.
  Capability `mid-turn-steering`.
- Gateway: server-side pending inputs. `chat.send` / `sessions.send` answer
  with the turn's `task_id` and the effective `queue_mode` (`chat.send` now
  accepts `queueMode`); `chat.history` lists `pending_inputs` (queued messages,
  oldest first); `chat.abort {taskId}` / `sessions.abort {taskId}` withdraws a
  queued message (`withdrawn: true`, removing a follow-up's already written
  user row) or stops just that running turn.
- Engine: a repetition guard stops a streamed response that degenerates into
  the same line, paragraph or short phrase over and over, instead of letting it
  run to `max_tokens`. It watches the visible text and the reasoning
  separately, starts checking at 16k characters and reads only the last 64k on
  a growing schedule, so its cost stays bounded. On a trip the provider stream
  is closed, the text is kept up to the first repeated copy, tool calls the cut
  response started are dropped, and the response is continued once (like an
  output-limit cut); a second loop ends the turn with `repetition_detected`.
  The cut call's usage is counted as an estimate (request-size estimate in,
  streamed text and reasoning out), so turn totals and token budgets include
  it. Tune or disable it under `[llm.repetition_guard]`.
- Engine: when a reply ends by writing a tool call out as text (a JSON call in
  a code fence, ReAct `Action:` / `Action Input:` lines, an "I'll call
  `read_file`" line followed by the arguments, or tool markup that was not
  turned into a call) and nothing ran, the engine retries that model call
  once with a short nudge to call the tool natively. The written-out call is
  held back while it streams, so the user never sees it as the answer; the
  nudge goes on the retried request only and is not stored in history. The
  detector only fires on a call-shaped payload that ends the reply and names
  a tool offered on that request, and not on text that explains or shows a
  call. It uses the existing provider retry budget (`max_provider_retries: 0`
  turns it off) and `max_turn_llm_calls`; a second miss ends the turn as
  before. Retries show as `text_tool_call` in the decision log's
  `turn_policy_decision` entries and in the turn timing `retries` breakdown,
  with a `provider_text_tool_call_retry` warning.
- Tools: a tool call whose name misses only by decoration resolves to the one
  tool it means: a `functions.`/`tools.` prefix and a `:<n>` counter are
  dropped, case is ignored and `/` reads as `_`. The match must be unique among
  the tools the session can see; MCP tool names are only ever matched exactly.
  The engine resolves the name as the call arrives, so concurrency, timeouts,
  approvals, stream events and the saved `tool_use` block use the real name.
- Tools: arguments are validated against the tool's schema before hooks,
  policy and approvals. Lossless mistakes (`"5"` for an integer, `"true"` for
  a boolean, a JSON-encoded string for an array or object) are coerced;
  anything else is rejected with `ToolArgumentsRejected`, naming each failing
  argument path and the expected type, instead of a generic type error from
  the handler. Coerced values are what the transcript keeps and what the
  next request replays. A rejection is marked retryable (a corrected call
  should run), and identical rejected calls still count toward the
  repeated-failure guard.
  `POST /api/v1/tools/invoke` answers such a call with `400 INVALID_REQUEST`.

### Changed
- Provider: tool calls a model writes as text are hidden from the user only
  when they actually run. One format table now drives both the stream guard
  and promotion, and covers `<invoke>` (bare or wrapped),
  `<tool_call>{json}</tool_call>`, `<function=name><parameter=k>v</parameter></function>`,
  `to=functions.<name>` channel markup and the trailing `tool_name{...}`
  fallback. Before, `<tool_call>` and `<function=...>` calls were hidden but
  never run, and channel markup was shown raw.
- Provider: a tool call quoted inside a fenced code block or inline code is
  never run or hidden. Before, an `<invoke name="exec">` example in a
  ```` ```xml ```` fence was executed. Promotion now also needs the reply to be
  one block of calls (prose before and after is fine), only names tools
  offered that turn, and caps names at 120 characters and payloads at
  256 KiB; anything rejected stays visible as written.
- Engine: prose after a promoted text-form call stays visible; the stream
  guard no longer drops everything after the first call marker, and markup
  that did not run (unknown tool, truncated payload, a native call in the
  same reply) is released instead of silently removed.
- Web console, desktop app and channel deliveries no longer hide tool-call
  markup in assistant text (`<invoke>`, `<tool_call>`, `<minimax:tool_call>`,
  `<parameter>`): the engine already cuts the calls it ran, so markup that
  reaches the display never ran and is shown. The chat Markdown renderer
  shows such tags literally instead of letting the HTML sanitizer drop them.
  The non-call scaffold filters (`<details><summary>View areas around line`,
  `<effect_calls>`, `<angle brackets>`) are unchanged.
- Engine: the context compaction summary now has fixed sections (Goal,
  Constraints and preferences, Done, In progress, Blocked, Key decisions,
  Next steps, Critical context), and a later compaction revises the previous
  summary instead of writing a new one; a long history split into chunks now
  yields one revised summary rather than one per chunk. The files read and
  modified by the compacted tool calls are appended by the engine, merged
  across compactions and capped, so the model can neither drop nor invent
  them. Applies to the in-turn, the proactive (between-turns) and the manual
  (`/compact`, `sessions.compact`) compaction. A manual compaction revises
  the newest stored summary and replaces it in replay, instead of adding a
  second summary that knows nothing of the first.

### Fixed
- Engine: a tool batch runs in the model's order again. Shared (`parallel` /
  `keyed`) calls queued behind every exclusive call, so in `[write, read,
  read, write]` the second write ran before the two reads.
- Engine: the progress watchdog now acts instead of only logging. When a tool
  call keeps returning the same result, or two calls alternate with nothing
  new, the model gets a `[Loop check]` note on that result; the next repeat is
  answered with "not run" results instead of being executed, and a second one
  in the same turn ends it with `loop_detected` and a message for the user.
  Calls whose results change, and status polls, are not refused (polls get a
  much larger allowance). The guard and the repeated-failure streak both reset
  on every new message. `[tools] loop_guard = "observe"` restores log-only.
- Gateway: restart recovery now resumes a turn that a message was steered
  into before the crash. The steered message's task (ended `steered`) no
  longer counts as newer work that supersedes the turn it joined, so the turn
  is resumed and the model sees the message once, where it came in. A steer
  message still waiting when the process died is no longer lost: its text is
  kept on its task's ledger row until written, and recovery writes it after
  the interrupted turn so the resumed turn answers it. The resume turn's own
  input is now written to the transcript before it runs, so the history load
  no longer drops the user's newest unanswered (or restored) message in its
  place.
- Engine, gateway: a message steered into a running turn now shows where it
  came in. `chat.history` (web console, desktop app) shows the work done
  before the message, then the message, then the work after it, instead of
  the message above one assistant reply that also held the earlier work with
  the texts run together; the live view splits the same way when
  `session.event.steering` arrives, and a reload mid-turn lists the settled
  part above the message while `in_flight_run.text` restarts at it. A message
  taken when the model answered is put on record before the next model call,
  so a crash during that call no longer loses the answer or reads the two
  user rows as a fresh, unanswered input. `classify_transcript_tail` no longer
  counts rows steered into the turn as trailing input, and now does count a
  follow-up queued mid-turn that sorts before the rewritten in-progress row.
- Provider: each assistant message now records the provider, model and API
  family that produced it (stored in the transcript record; older rows read
  as unknown). After a model switch (router tier, failover, `/model`), a
  request to a different model no longer replays the previous model's signed
  thinking, `redacted_thinking`, OpenRouter `reasoning_details` or Gemini
  `thought_signature`, and tool-call ids are rewritten to the target API's
  format (Anthropic charset, OpenAI 40 characters, Mistral nine
  alphanumerics) with their tool results kept paired. Plain text and
  `reasoning_content` stay. Replays to the same model, and history without
  provenance, are sent unchanged.
- Engine: a turn's tool rounds are now durable while it runs. The turn keeps
  one in-progress transcript row, rewritten when a round's calls are issued
  and again when their results are in, and the final row replaces it in the
  same transaction, so a finished turn still leaves exactly one row and its
  usage is rolled up once. A crash or kill mid-turn no longer loses calls
  that already ran (a trade, a sent message, a file write): they stay in
  history, and `chat.history` shows them once the turn is no longer live.
- Engine: a tool call without a recorded result is no longer deleted from
  history together with the assistant text around it. It is kept and given an
  error result saying its outcome is unknown and to check the current state
  before repeating it; a real result that sits elsewhere in the same step is
  moved next to its call.

## [2026.10.27] - 2026-10-27

### Added
- Gateway: `POST /api/v1/rpc` calls one RPC method over plain HTTP behind the
  normal bearer auth: `{id?, method, params?}` in, `{id, ok, payload | error}`
  out, with the HTTP status taken from the error's category. Only an
  allowlist is reachable: reads, and methods that create, rename or send
  (`chat.send` runs a turn exactly as over the WebSocket); config writes,
  secrets, env, trading, restarts and deletes answer `403 FORBIDDEN`.
- Gateway: `hello-ok.features.capabilities` lists additive features a client
  can gate on (`typed-errors`, `challenge-ts`, `auth-rate-limit`, `rpc-http`).
- Gateway: a closed set of top-level error codes (`INVALID_REQUEST`,
  `UNAUTHORIZED`, `FORBIDDEN`, `NOT_FOUND`, `METHOD_NOT_FOUND`,
  `UNAVAILABLE`, `RATE_LIMITED`, `INTERNAL_ERROR`) with the specific reason in
  `details.code`; existing codes keep working and map to a category. A
  protocol-version mismatch now says `PROTOCOL_MISMATCH` with both version
  ranges and whether a reload fixes it.
- `agentos doctor` reports risky gateway exposure: `gateway.bind_no_auth`,
  `gateway.allowed_origins_wildcard`, `gateway.cors_wildcard_with_credentials`,
  `gateway.trusted_proxy_unset`, `gateway.auth_rate_limit_off`,
  `gateway.rate_limit_loopback_exempt_behind_proxy` and `gateway.token_short`,
  each with a command that writes the fix to the config file. It reads them
  from the running gateway, presenting the token from `--token`,
  `AGENTOS_GATEWAY_TOKEN` or `auth.token`, and from the config file when no
  gateway answers (one that refuses to start, or admits nobody).
- Docs: `docs/remote-access.md` — SSH tunnel, Tailscale Serve, reverse proxy
  with trusted-proxy mode, token rotation, and what never to do. Every recipe
  writes the config file and enforces auth before anything is exposed.
- The Python gateway clients (CLI and MCP bridge) reconnect after a dropped
  socket (1 s backoff doubling to 30 s), renew session subscriptions from the
  last `stream_seq`, close and reconnect on an event-sequence gap, and stop on
  a wrong token or a protocol mismatch. The CLI gives up after 60 s without a
  gateway, so `agentos chat` prints "reconnecting…" during an outage and the
  old "Gateway connection lost" error when the gateway does not come back.
- Gateway supervisor contract (#3682): `/ready` now returns
  `{ready, state, failing, ...}` with `state` one of `starting`, `ready`,
  `draining`, `safe_mode` (`503` while starting or draining), and a new
  public `/startupz` answers `200` once channels and the router preload have
  settled. A WebSocket `connect` during boot gets a retryable `UNAVAILABLE`
  (`details.code: "STARTUP_SIDECARS"`, `retry_after_ms`) and close `1013`
  instead of a half-started gateway; the CLI, the web console and the desktop
  app retry it. The `shutdown` event carries `restart_expected_ms` (an
  estimate for an in-place restart, `null` for a terminal stop) and the
  console reconnects when the gateway said it would be back.
  `agentos gateway status --json` adds `drain_budget_ms`, `active_turns` and
  the gateway's `runtime.state` (new `gateway.status` RPC). `hello-ok`
  advertises it as the `supervisor-contract` capability.
- `agentos gateway install` / `uninstall` / `status --deep` (#3690): run the
  gateway as a macOS LaunchAgent (`dev.useagentos.gateway`: `KeepAlive`,
  `ThrottleInterval 10`, `ExitTimeOut` 54 s = the worst-case stop + 10 s) or a Linux
  systemd user unit (`agentos-gateway.service`: `Restart=always`,
  `RestartSec=5`, `RestartPreventExitStatus=78`, `KillMode=mixed`,
  `TimeoutStopSec=54`). Installing
  the same unit twice is a no-op (also from a shell with another `PATH`; the
  unit carries the installing shell's `PATH` after the standard dirs); a
  different unit under the same name is refused. `agentos gateway stop` on a
  service-run gateway names the service and how to stop or uninstall it.
  Under launchd an exit-78 boot waits 5 s, doubling up to 5 minutes, before
  exiting, so a broken config is not respawned every 10 s. Not supported on
  Windows.
- Crash-loop breaker (#3690): every boot is recorded in the gateway database
  with a 30 s heartbeat, and three unclean boots that ended within five
  minutes start the gateway in safe mode —
  control plane up, channels, cron and heartbeat held back, `/ready` and
  `agentos doctor` say so. It clears by itself once the window drains;
  `agentos channels start` (new, and the `channels.start` RPC) leaves it at
  once, or starts a single channel to find the one that crashes the gateway.
- Sleep/thaw detection and a channel health sweep (#3691): a 30 s maintenance
  tick notices a machine that slept, restarts idle channels, wakes the
  scheduler and logs `gateway.thaw`; every 5 minutes it restarts channels that
  are `disconnected`, `stuck`, `start_failed` or `stale-socket` (no inbound
  event for 30 minutes), at most once per two sweeps, and never one stopped
  on bad credentials or blocked. A restart whose start fails (no network yet
  after a wake) is retried with backoff instead of leaving the channel
  stopped. `channels.status` reports each channel's `state`, `last_event_at`,
  `terminal_reason` and `start_error` plus the policy and the last sweep/thaw;
  `agentos channels status` shows the state, the reason and safe mode;
  `/ready` names down channels in `failing`; doctor flags a terminal channel
  with the fix.
- Cron jobs take a `concurrency` policy (`forbid` default, `replace`, `allow`)
  for a run that comes due while the previous one still runs
  (`agentos cron add|update --concurrency`, `cron.add`/`cron.update`), and
  `cron.list` rows carry `concurrency` and `health`
  (`consecutive_failures`, `last_error`, `degraded` at 3 failures in a row).
  A run in progress no longer clears the job's last error. (#3699)
- Desktop app: when the gateway it starts exits with code 78 (configuration
  error) it runs `agentos doctor --json` once, retries the start once, and
  otherwise shows the exit code with doctor's top finding and fix. A spawned
  gateway counts as running once `/ready` answers `200` (`/health` on older
  engines), and the gateway status carries `detail` and `exitCode`. (#3682)
- Gateway: approval prompts are pushed to the operator's consoles the moment
  they are queued or settled, as `approval.requested` / `approval.resolved`
  WebSocket events, for every kind of approval (commands, plugins, coding
  agents, coding-agent questions). The web console and the desktop app show a
  prompt straight away instead of polling for it (up to 30 s late), and read
  the list over REST only once per reconnect (#3678).
- Gateway: `chat.send`, `sessions.send`, `sessions.create`, `cron.add` and the
  approval resolves accept an `idempotency_key`; a retry with the same key gets
  the first answer instead of doing the work twice, also after a gateway
  restart for messages. The web console, the desktop app and the Python
  clients (CLI, MCP bridge) send one with every message and resend it after a
  dropped connection (#3689).
- Gateway: `sessions.messages.subscribe` and `chat.history` report the running
  turn as `in_flight_run` (what it has written so far), or `null` when nothing
  runs; the web console and desktop app use it to restore or end the live
  reply when a chat is reopened (#3687).
- Gateway: `chat.history` takes a `delta_cursor` to fetch only the messages
  after the ones a client already has, and a new `chat.entry` method returns a
  message too large to include in a history page; the web console and desktop
  app show such a message as "Message truncated (N KiB) · Show full" and read
  only the new messages on reconnect (#3696).
- Gateway: `hello-ok.features.capabilities` also lists `terminal-replay`,
  `approval-events`, `inflight-snapshot` and `idempotency-keys`.
- Gateway bind modes: `[gateway] bind = "loopback" | "lan" | "tailnet" | "custom"`
  and `agentos gateway run|start --bind-mode`. `tailnet` listens on the
  `tailscale ip -4` address and on `127.0.0.1` in one process, and fails to
  start instead of falling back to `0.0.0.0` when Tailscale is unavailable.
  `--listen` / `--bind` keep working and count as `custom`; `status`, `stop`
  and `restart` follow the bind mode `start` recorded (#3692).
- `[gateway] public_origin` declares the browser origin a public deployment is
  opened at. The gateway refuses to start the Control UI on a specific public
  address without it (or `control_ui.allowed_origins`), with the fix in the
  error (#3692).
- Ticketed downloads: the `artifacts.download` RPC mints
  `/api/v1/artifacts/download/<conn_id>/<ticket>` for an artifact or an
  attached file — 32 random bytes, five minutes, bound to the WebSocket
  connection that asked and revoked when it closes, at most 128 live per
  connection. The URL needs no `Authorization` header, answers `HEAD`, one byte
  range and `?variant=thumbnail` (PNG up to 1200 px for still images), and is
  served with `Content-Security-Policy: default-src 'none'; sandbox`,
  `Content-Disposition: attachment`, `Cache-Control: no-store` and
  `X-Content-Type-Options: nosniff`. The web console and the desktop app load
  previews, audio, cards and downloads through it, so no token appears in a
  page URL any more and image previews work on token-auth gateways. A file is
  verified once per change of size, mtime or inode, off the event loop
  (#3693).
- Web Push for approvals: Settings → *Push notifications for approvals* in the
  web console subscribes the browser (RPCs `push.web.vapid_public_key`,
  `push.web.subscribe`, `push.web.unsubscribe`). Each approval is pushed with a
  deep link and a TTL equal to its remaining lifetime, and replaced when it is
  resolved by a notice saying how (granted, denied, expired, or cancelled
  because its run stopped), sent from the same queue write as
  `approval.resolved`. RFC 8291/8292 with a VAPID key
  generated once into the state directory; endpoints must resolve to public
  addresses at subscribe time and are dialled through the connect-time SSRF
  guard; `[push] web_enabled = false` turns it off (#3694).
- An approval raised by a subagent or coding-harness child now names its
  parent sessions as well (`audience_session_keys` in the queue, the
  `approval.requested` event, the `/api/approvals` listing and
  `approval.list`). The parent's chat view shows
  its turn as waiting for approval, and when the parent is a Telegram, Discord
  or Slack conversation the prompt with buttons is sent there too (#3694).
- `POST /api/v1/tools/invoke` runs one tool without a model turn under the
  same policy chain as an agent's tool call, unattended and sandboxed:
  `dry_run` returns the resolved policy, an approval requirement answers `403`
  with the `approval_id`, `idempotency_key` replays or answers `409` with
  `details.code = "REQUEST_CONFLICT"`; errors use the typed shape (a category
  in `code`, the reason in `details.code`). Deny by default: only tools declared read-only run; shell
  and code execution, file and memory writes, session spawning/sending,
  scheduling, gateway control, outbound messages, browser, paid media and
  trading tools answer `404` whatever the flags say, file-writing arguments are
  refused, and only `[tools.invoke] allow` in `agentos.toml` lifts a tool
  (config RPC writes cannot) (#3695).
- Config file hot reload (`[gateway] config_reload`, default on): edits of the
  active config file are validated and applied while the gateway runs; keys
  read only at startup are reported as pending (`config.changed` event,
  `agentos doctor`), and an invalid edit keeps the last good config and logs
  `config.reload_skipped` (#3697).
- Lifecycle hooks `gateway:startup`, `gateway:shutdown` (5 s budget) and
  `gateway:pre-restart` (10 s) for in-process code
  (`lifecycle_hooks.register_lifecycle_hook`) and for file-only shell commands
  in `[hooks.lifecycle]`, run after in-flight turns drain; a command that runs
  past the budget is killed with its whole process group (#3697).
- Inbound webhooks `POST /api/v1/hooks/agent`, `/wake` and `/<name>` with their
  own `[hooks] token` (the gateway token is refused; wrong tokens count
  against `[auth.rate_limit]` in a budget separate from the gateway token's,
  so a locked-out sender gets `429` without locking the gateway), five-minute
  `idempotency_key` dedupe (`409` for a reused key with another body), a
  per-hook rate limit (`429`), a fan-out cap per rolling hour, and
  `[hooks.routes.<name>]` agent / session / message template mapping (#3697).
- `hello-ok.features.capabilities` advertises `artifact-tickets`,
  `config-reload`, `tools-invoke` and `web-push`.
- Web UI and desktop app: a truth badge for the runtime. The Web UI's
  sidebar status bar and the desktop's toolbar now say Ready, Degraded,
  Connecting, Blocked, Offline or Unknown, how fresh the view is
  ("Live · 12 s", "Snapshot · 3 min", "Unavailable"), and offer exactly one
  recovery action (Retry connection, Start gateway on the desktop, the
  attention inbox, or Health). It is derived from the connection's own
  frames, the gateway's typed handshake refusal, an announced restart,
  `doctor.status` and `/ready` (`state`, `failing`), refreshed on
  connect and the gateway's tick, with no polling timer of its own.
- Web UI: an attention inbox (`g i`, with a nav count) listing approvals of
  every namespace, pending agent questions (`ask_user`) and typed runtime
  issues in one place, each answerable in place, with duplicates grouped
  ("Seen in N sessions") and deep links into the owning session. The
  desktop app has the same list as a "Needs you" panel in the toolbar,
  where runtime issues can also restart the gateway after a confirmation.
- Web UI and desktop app: typed runtime issues from `doctor.status`
  findings and the connection state (`gateway_unreachable`, `auth_failed`,
  `protocol_mismatch`, `model_auth_required`, `rate_limited`,
  `channel_terminal`, `safe_mode`, `update_failed`, `doctor_warning`) with
  fix steps in place and a per-session dismiss.
- Web UI: cron job cards show a job's failure streak and last error, with a
  Degraded badge once the engine marks it degraded (3 failures in a row),
  from the `health` block on `cron.list`; an older gateway's
  `consecutive_errors` and last error are read with the same threshold. An
  overlap policy picker (`forbid`, `replace`, `allow`) appears when the job
  carries `concurrency`. The desktop's job detail shows the Degraded chip
  too.
- A contract test (`tests/test_console_required_methods.py`) fails CI when
  the Web UI or the desktop app calls an RPC method the gateway does not
  advertise in `features.methods`.

### Changed
- Gateway: requests on one WebSocket no longer run strictly one at a time. Up
  to four run at once; requests on the same session keep their order, a
  request naming no session still waits for the ones before it, and
  session-less reads such as `sessions.list` no longer wait behind another
  session's slow `chat.history`. A request that cannot start within 30 s
  answers `UNAVAILABLE` with `REQUEST_START_TIMEOUT` (retryable) and still
  holds back the requests queued behind it until its own predecessor ends.
- Gateway: outbound backpressure is counted in bytes. Past
  `max_buffered_bytes` (50 MiB) queued for a client that is not reading,
  periodic refreshes are dropped with their `seq` consumed (the client sees
  the gap and resynchronizes); anything else closes the socket `1008 slow
  consumer`.
- Gateway: `auth.mode = "trusted-proxy"` is accepted on a non-loopback bind
  (admission checks the real transport peer), `auth.trusted_proxy` takes CIDR
  blocks (an IPv4 block also matches the `::ffff:` form a dual-stack listener
  reports), and `X-Forwarded-For` is walked right to left skipping trusted hops
  instead of trusting its left-most entry; a forwarded address naming the
  gateway host itself is ignored as spoofed.
- The web console, the desktop app and the Python clients send a `client`
  block `{id, version, platform, mode}` and an exact protocol range in
  `connect`; the challenge carries a timestamp and `hello-ok.auth` echoes its
  nonce.
- `agentos gateway stop` and the desktop app send a second SIGTERM (cancel
  the turns still running) before falling back to SIGKILL.
- `agentos gateway run` exits `78` (`EX_CONFIG`) instead of `2`/`1` when only a
  configuration change can fix the start: a config file that is not valid
  TOML (previously a traceback) or does not validate, a schema migration that
  cannot apply, a public bind without auth. Other startup failures still exit
  `1`; other commands keep exit `2` for a bad config. (#3682)
- Gateway: stopping a chat (Stop, `sessions.abort`, `/abort`) also stops the
  coding agents and subagents it started, waits until everything has ended,
  and names the runs it stopped; if a child does not stop in time it says
  which (`ABORT_INCOMPLETE`) instead of reporting success (#3688).
- Gateway: assistant text arrives display-ready in history and while it
  streams: reply directives, "generated artifact omitted" markers and tool-call
  text a model leaked into its answer are removed by the gateway, so Telegram,
  Discord and Slack replies are cleaned the same way as the web console (#3696).
- Gateway: a `chat.history` page stays under 6 MiB; a message over 128 KiB
  comes back as a short placeholder instead of one huge frame (#3696).
- One browser-origin policy now guards the WebSocket handshake, `/api/*`
  requests and CORS on every bind, not only on loopback: declared origins, then
  a private address opened as itself (`http://192.168.1.20:18791` on a LAN
  bind), then a loopback origin on this machine. A non-loopback bind used to
  accept every Origin and reflect it through CORS with credentials. CORS never
  answers `*`; `cors.allowed_origins = ["*"]` (the old default) adds nothing.
  The gateway's own `http://localhost:<port>` and `http://127.0.0.1:<port>`
  are always allowed, so a LAN bind never locks out the local browser (#3692).
- Off loopback the `Host` guard answers to IP addresses, `.local` / `.ts.net`
  names and the hostnames of declared origins instead of any name; another
  name gets `400` naming `[gateway] public_origin` (#3692).
- `agentos doctor` reports `gateway.cors_wildcard_with_credentials` as `info`
  instead of `warn`: under the origin policy a `*` CORS entry allows nothing
  on any bind (#3692).
- Approval buttons on Telegram, Discord and Slack resolve a request only in the
  chat its session is delivered to (a child session's parent chat, the main DM
  session's last chat). A paired sender could previously approve any request
  whose session key named no channel, a web console or desktop prompt
  included (#3694).
- Web UI and desktop app: updating AgentOS now goes through a preflight
  that lists running sessions, scheduled jobs due in the next 10 minutes and
  pending approvals; a pending approval blocks the update with the reason,
  and the update only starts once confirmed.
- Web UI: controls that cannot be used right now stay visible, disabled,
  with the reason (approval answers, in the Approvals page and the global
  approval prompt, and cron Run/Pause while the gateway is offline or the
  scheduler is not running), instead of failing silently.
- Web UI: the global approval prompt has an "Answer later" button that
  swaps it for a small dock ("1 approval waiting", Answer now, Open inbox),
  so the rest of the console, its keyboard shortcuts and the status bar's
  recovery action stay usable. A new approval brings the prompt back.

### Deprecated
- `GET /api/v1/artifacts/{id}?sessionKey=` and
  `GET /api/v1/attachments/{sha256}?sessionKey=`: they keep working for this
  release, log a deprecation warning on first use, and can be turned off now
  with `[artifacts] legacy_session_key_urls = false` (#3693).

### Fixed
- Web UI and desktop app: a connection that goes silent (no frame for 2.5
  tick intervals) is now dropped and reopened at once, instead of waiting
  out the browser's close handshake, and "Retry connection" forces a new
  socket when the current one still looks open but has gone silent.
- Scheduler: `cron.run.finished` is published only after the run is recorded,
  so a client that re-reads `cron.list` on it sees the new status, failure
  streak and last error instead of the previous ones. The event now carries
  the job's updated `health` (`consecutive_failures`, `last_error`,
  `degraded`), `lastStatus`/`lastResult`, `nextRun`, the run (`runId`,
  `status`, `error`, `durationMs`) and the job as `cron.list` renders it, so
  no re-read is needed; runs that fail before delivery (a handler that raises
  early, a timeout) now get the event too. A run's delivery status shows the
  WebSocket leg as `ws:queued`. (#3699)
- Gateway: SIGTERM — what `agentos gateway stop`, the desktop app, launchd
  and systemd send — now runs the same orderly shutdown as Ctrl+C: turns get
  up to 30 s to finish, channels stop, clients receive the `shutdown` event,
  sockets and MCP clients close (concurrently, 2 s at most, so a client that
  stopped reading cannot stall it), and the process exits 0. A second signal
  cancels the remaining turns. Before, the process died before any of that
  ran. A stop signal during an in-place restart no longer re-executes a new
  gateway.
- Gateway: the `shutdown` event is delivered before the socket closes; it was
  queued and then dropped with the connection.
- Gateway: the advertised payload limits are enforced. Messages before
  `hello-ok` are capped at 64 KiB by the transport, which refuses a larger
  one (also fragmented or compressed) with `1009` before reading it, so
  unauthenticated sockets cannot park large frames in memory; after the
  handshake the cap is the advertised 25 MiB `max_payload` instead of
  uvicorn's 16 MiB default.
- Gateway: `connect` params and every request envelope are validated against
  the protocol models; malformed ones answer `INVALID_REQUEST` with typed
  `details` (`INVALID_FRAME`, `INVALID_CONNECT_PARAMS`, including an inverted
  protocol range) instead of failing deeper in. The web console's old
  `client: {name}` shape is still accepted.
- The web console reconnects when the socket drops in the middle of the
  handshake instead of staying disconnected.
- Gateway: the cron scheduler's startup catch-up no longer runs before its
  handlers are registered, which could fail the first missed reminder or
  script job with "No handler registered" and leave it with no next run.
- Scheduler: the next wake is planned on both the wall and the monotonic
  clock, so after a laptop sleep each overdue job runs once (missed runs
  coalesce) and a clock set back never fires a job early or twice. Sleep
  gaps, backward clock jumps and late wakes are logged. Agent jobs missed
  while the gateway was down wait `[scheduler] startup_agent_delay_seconds`
  (default 120) after boot instead of competing with channel start-up; the
  catch-up cap (5) and the 10 s stagger are unchanged. (#3683)
- A follow-up turn on a finished coding-agent or subagent session now shows
  in a view left open on it; it used to restart the session's stream
  numbering, so the view dropped the new turn as already seen.
- Stopping a run that waits on an approval withdraws the prompt from every
  console, and an expired prompt goes away on its own instead of staying on
  screen.
- After an interrupted turn (a second message under the interrupt queue
  mode) the session no longer reads "killed" while the replacement runs,
  and the replacement's end is announced.
- `agentos sessions abort` says which child runs it stopped and which are
  still running.
- A run now always ends with exactly one `done` / `error` event, including
  after a cancel or a crash, and the run's end is replayed to a client that
  reconnects late. A coding-agent child stopped together with its parent no
  longer stays "Working" (#3677).
- A turn cancelled right after it was queued no longer leaves its task (and
  anything waiting on it) hanging.
- Gateway on Windows: `[hooks.lifecycle]` shell commands, which need
  `/bin/sh`, are logged as failed with a reason that says so instead of a
  bare "file not found", and are never started; in-process lifecycle hooks
  still run. Killing a hung command no longer assumes POSIX process groups.
- CLI: `AGENTOS_LOG_LEVEL` accepts only the standard level names; `TRACE`
  stays unknown (and falls back to INFO) even after uvicorn has registered it
  in the same process.

### Security
- Gateway: wrong tokens are rate limited per client address across HTTP and
  the WebSocket (`[auth.rate_limit]`, on by default): 10 failures in 60 s lock
  the address out for 5 minutes whatever `Origin` its attempts carry (HTTP
  `429` + `Retry-After`, WebSocket `UNAUTHORIZED` with
  `details.code = "AUTH_RATE_LIMITED"`). A missing token never counts. A
  loopback address is slowed down (250 ms to 5 s) instead of locked out, but
  its browser attempts share a second, lockable budget that rotating `Origin`
  cannot escape. Behind a same-host proxy set `auth.trusted_proxy` so the
  lockout applies per forwarded client.
- Gateway: at most 128 sockets per client address may wait in the handshake;
  more are refused before the upgrade completes (HTTP 403).

## [2026.10.25] - 2026-10-25

### Added
- Desktop app: a collapse / expand all button beside the "+" in the
  sidebar's Projects header. With any folder open it folds every project
  shut; with all of them shut it opens them all. Icon only, like the "+",
  and the result is remembered across a relaunch like a single folder's.

### Changed
- Desktop app: a finished `oneshot` coding-agent session (Claude Code, Codex,
  Gemini) now reads Ended in its session bar, with no End session button to
  click. It still resumes: the next message spawns the harness again.

### Fixed
- Desktop app: the gateway it starts now gets the login-shell directories
  (`~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin`) on its PATH, not
  the bare PATH macOS gives an app opened from Finder or the Dock. Coding
  agents installed with Homebrew or npm, such as Codex, failed with
  "needs codex on PATH" even though they were installed.

## [2026.10.23] - 2026-10-23

### Added
- Desktop app: Settings › Channels, the Web UI's Channels screen inside the
  app. Every configured messaging adapter with its live status, connected
  time and restart count; a guided sheet to add a channel or configure one
  from the gateway's adapter catalog (secrets write-only, a blank one keeps
  what is stored); an Enabled switch, Restart and Remove per channel; and
  Telegram pairing (pair, deny, disconnect) in the card. Same RPCs as the
  console (`channels.status`, `channels.pairing.*`, `onboarding.channel.*`)
  with the config snapshot's revision on every write.

### Fixed
- Web and desktop chat: a session whose turn ended while it was off-screen
  through a task-only terminal (Stop, a kill, a steer, a gateway restart) no
  longer reopens as "Running" with a Stop button and a cursor for good; a
  coding-harness child in that state read "Working · Starting Claude Code…"
  after its parent had long finished. The subscribe answer's run state now
  wins over a parked live view and over replayed frames that no `done` frame
  closes: the stale bubble is dropped and the thread re-read from history,
  and a task terminal for a backgrounded session discards its parked view.

## [2026.10.20] - 2026-10-20

### Added
- `acp.status {session_key}` gateway RPC: one status object for any ACP
  session (live, idle or closed) with `agent_name`, `activity`,
  `activity_kind`, `turn_tool_calls`, `idle`, `closed`, `mode`,
  `harness_mode`, `cwd` and `last_turn`. `acp.sessions` rows carry the same
  live progress fields, and a harness that is still starting is listed.
- ACP completions (`session.event.subagent_completion` and the parent's
  system message) carry `runtime`, `acp_agent`, `acp_agent_name`, `cwd`,
  `mode`, `harness_mode` and a structured `usage` object next to the
  `Stats:` string; other subagents report `runtime: "subagent"`.

### Changed
- Desktop Trade tab: token rows name their network with its mark alone (the
  name is the tooltip), so a long ticker no longer pushes the chain or the
  copy-address button onto a second line in the chat-side panel or the desk.
- The agent's own emoji is now ⚙️ instead of 🧢, both in the system prompt's
  product identity and in the desktop Trading desk's managed `IDENTITY.md`.
- A finished `oneshot` ACP child is now idle, not closed: a follow-up
  (`sessions_send`, or the user typing into the child) resumes its harness
  session in a new process. If the harness cannot resume, a fresh session
  starts and the turn's text says so. Only `acp close` / `subagents kill`
  end a session.
- `[acp] stream_delivery` defaults to `live`: child sessions stream the
  harness's text as it arrives.
- `acp.cancel` / `acp.close` also cancel the session's queued and starting
  turns; `acp.close` reports `closed: true` plus `was_live`.
- The `sub-agent` skill and the spawn `cwd` refusal agree with the cwd
  policy: the workspace is for read-only work, writes need an
  `[acp] allowed_cwds` project or a worktree, and a refusal
  (`ACP_CWD_NOT_ALLOWED`) first asks the agent to check its guess (folders
  named in a task usually live in the workspace), then names the exact
  `agentos config set` command.
- Deferred tool loading. `subagents` (list, stop or steer your children) is
  no longer hidden from the main agent: it joins the deferred set, which now
  holds 25 rarely used builtins; deferral still cuts a stock request from 64
  to 40 tool schemas. `sessions_spawn(runtime="acp")` loads it into the session, so a
  parent asked to stop a harness has it at hand; it had fallen back to
  `agentos acp close` through `exec_command`.
- `acp.cancel` / `acp.close` reject a key that is not an existing ACP
  session (`NOT_FOUND` / `ACP_SESSION_INVALID`; `agentos acp close` exits
  non-zero) instead of reporting success for a made-up key.
- A completion for an ACP run the user stopped says so to the parent
  (`stopped_by: "user"`, and the wake text): "The user stopped this Claude
  Code run after N tool calls (m:ss). Do not restart it; ...". A parent's
  steer is not reported as a stop.
- Tool rows in an ACP child transcript are named with a short label built
  from the tool call ("Run git status", "Read ~/app/x.py", "Looking up
  tools"); the ACP kind moves to `input.acp_kind`. `acp.status` activity
  uses the same labels.
- An ACP completion's `result.text` is the harness's final answer (the text
  from its last substantial run, at least 40 characters and half the longest
  run, to the end), so a closing remark after a last tool call no longer
  replaces the report; narration split by tool calls is kept as separate
  paragraphs in the child transcript.

### Fixed
- A resumed ACP turn was charged the whole session's cost: Claude Code's
  reading is cumulative per ACP session and can carry over a resume, so the
  cost baseline is now keyed by ACP session id instead of process.
- A stopped ACP turn left nothing in the child transcript: its tool calls
  and text are kept with a "Cancelled after N tool calls (m:ss)." row, and
  its duration, tool calls and cost reach `last_turn` and the completion.
  A stopped child still takes follow-ups.
- A turn sent into a closed ACP session (or refused for any other reason
  before the harness ran) was invisible in the desktop: the error event was
  wiped by the history resync that follows it. Refusals and failed harness
  turns now log `acp.dispatch.turn_refused` / `acp.dispatch.turn_failed`
  and leave an `Error: ...` row in the child transcript.
- One slow request no longer holds back the rest of its WebSocket: requests
  on a connection are still answered in order, except `chat.suggestNext`
  (an auxiliary model call at every turn end), `acp.doctor`,
  `providers.probe`, `onboarding.channel.probe` and `trading.probe`, which
  answer when ready. `chat.history`, `sessions.list` and `acp.status` sent
  right after a turn ended waited ~4-5 s behind the suggestion.
- `subagents(action="list")` returns one short row per child (key, runtime,
  agent or harness, status, label, times, an 80-character task preview),
  running children first, with a `total`; a list that used to fill 8 kB with
  each child's full grounded task was emptied by the transcript cap.
- A stopped ACP run carries a user-facing `user_message` in its completion
  ("You stopped this Claude Code run after 21 tool calls (1:00)." / "Stopped
  by the agent after ..."), and its `last_turn` a `stopped_by` and `summary`
  instead of the agent-facing "cancelled by an operator" error text.
- A parent that stops its own ACP child (`subagents kill`) gets the completion
  recorded but is no longer woken by it, so it does not answer twice.
- An ACP turn whose prompt is with the harness but has no event yet shows
  "Waiting for Claude Code…" instead of "Starting Claude Code…".
- A long ACP answer cut to 12,000 characters made the parent redo the
  child's work. The completion's `result` now has `full_chars`, the parent's
  wake names the cut and the exact `sessions_history(session_key=...,
  answer_offset=N)` call, and `sessions_history` pages the rest of that
  answer in pages that reach the model whole.
- A parent asked to continue a stopped child spawned a new one after
  `resume_forbidden`. That error (and every ACP completion) now points to
  `sessions_send(session_key=<child>)`, which resumes the same harness
  conversation; a session key passed as `resume_session_id` is called out as
  such, and the child's record id is accepted next to its `acp_session_id`.
- `sessions_history(answer_offset=...)` pages arrived cut: 8,000-character
  pages were stored (and replayed in later turns) at the 2,000-character
  tool-result ceiling with "…". Pages are now at most 3,900 characters of
  encoded JSON and `sessions_history` keeps results up to 4,000, so every
  page reaches the model whole. One harness turn now keeps up to 100,000
  characters of text instead of 24,000, which had cut long reports before
  any paging. The truncated-answer wake line and the `sub-agent` skill also
  forbid copying files out of a harness's own directories.
- An ACP child's `activity` reads "Thinking…" once its tool calls have
  finished and no text has arrived, instead of the last command for minutes.
- Trading: base-unit conversions (`to_human` / `to_raw` in the PnL ledger) no
  longer round amounts past 28 significant digits, so large raw balances of
  18-decimal tokens convert exactly.
- Skills: the five `stack-trace-*-probe` skills no longer describe themselves
  as helpers of a `meta-stack-trace-investigator` skill that never shipped.

## [2026.10.19] - 2026-10-19

### Added
- Restart the gateway from chat. `/restart [force]` in the web console and
  the desktop app and, when `[gateway_control] chat_restart = true`, from any
  paired Telegram, Discord or Slack sender; the `gateway` tool's `restart`
  action works for the agent under the same toggle. The gateway acknowledges,
  drains the active turns (30s; `force` cancels them), re-executes itself in
  place so launchd, systemd, the desktop app and `agentos gateway start` all
  keep tracking the same process, and posts "Gateway restarted" back to the
  chat that asked. `agentos gateway restart` (new `--force`) and
  `agentos upgrade` use the same in-place restart for a healthy gateway they
  do not manage, which they used to refuse (exit 3) or silently skip with the
  old code still running. New RPC `gateway.restart`. Not available on Windows.
- Desktop Trade tab: each token in the holdings table has a copy icon next to
  its ticker that puts the token's contract address on the clipboard (native
  ETH, which has no contract, gets none).

### Changed
- The Bankr mark now sits on Bankr's purple tile (the square app icon) wherever
  it appears: the Skills page's Bankr tab and catalog cards, the desktop Skills
  panel, and the Bankr LLM Gateway provider tile in desktop Settings and the
  setup wizard, which now fills its plate edge to edge.

## [2026.10.16] - 2026-10-16

### Added
- ACP coding harnesses. The agent can delegate coding work to Claude Code,
  Codex, Gemini CLI, Cursor, GitHub Copilot, OpenCode and 20 more external
  coding agents over the Agent Client Protocol:
  `sessions_spawn(runtime="acp", acp_agent="claude", task=..., cwd=...)`
  starts the harness as a child session (`agent:<id>:acp:<hex>`), streams
  structured events, routes its permission prompts to the approval queue
  (`[acp] permission_mode`: `ask`, `approve-reads`, `approve-all`,
  `deny-all`), keeps resumable session records, and pushes the final answer
  back to the parent with a `Stats:` line (runtime, tokens, USD cost when the
  harness reports it). Harness processes hold leases and are reaped at
  gateway start; Codex runs with its own trusted `CODEX_HOME`. New
  `agentos acp list|doctor|run|sessions|cancel|close` commands (`run` drives
  a harness by hand with no gateway), `acp.agents`, `acp.doctor`,
  `acp.sessions`, `acp.cancel` and `acp.close` gateway RPC methods, an
  `[acp]` config section, and `docs/acp-agents.md`. The `sub-agent` skill is
  now a thin router onto this path (raw `codex exec` / `claude -p` only as a
  fallback) with current CLI flags.
- ACP runtime (`agentos.acp.runtime`): drives ACP harnesses over stdio in their own
  process group with a lease file and a redacted stderr log, normalizes `session/update`
  into `AcpEvent`s, resumes via `session/load`, enforces turn timeouts and the
  cancel -> SIGTERM -> SIGKILL ladder, isolates `CODEX_HOME`, and reaps harnesses left
  by an earlier gateway.
- ACP harness permission prompts and questions reach the operator through the
  approval queue (`acp` and `acp_elicitation` namespaces) under
  `[acp].permission_mode`; `approval.list` lists every namespace with a title
  and `exec.approval.resolve` accepts a `payload` for form answers.
- ACP sessions: `sessions_spawn(runtime="acp")` hands a task to a coding harness
  and pushes the result back to the parent with a `Stats:` line (runtime,
  tokens, cost when the harness reports it); `sessions_send` follows up or
  steers a persistent one, `subagents` lists and kills them, the new `acp`
  tool inspects and controls them, `worktree=true` gives the harness its own
  git worktree, and `[acp] allowed_cwds` lets it work outside the workspace.

- Turn timing trace. Every turn now records where its wall-clock time goes:
  per stage, per provider call (time to first event, first text, end of
  stream, tokens) and per tool batch (duration, calls, approval wait), plus
  totals (`pre_provider_ms`, `first_text_ms`, `provider_ms`, `tool_ms`,
  `approval_wait_ms`, `finalize_ms`, `total_ms`, `iterations`). It is logged
  as one `turn.timing` line per turn, stored under `timing` in the decision
  log (schema 16), and printed by `agentos replay`.
- Parallel tool calls by default. Every agent request now asks for several
  independent tool calls in one response (`parallel_tool_calls: true`), sent
  only where the API is known to accept it: api.openai.com (not the o-series
  reasoning models) and OpenRouter. Other OpenAI-compatible endpoints
  (OpenCAP, Bankr, Surplus, DeepSeek, Zhipu, Gemini-compatible, Ollama, local
  servers) get nothing, and Anthropic already allows parallel tool use, so no
  field is sent there. Subagents inherit the setting. `[tools] parallel_calls
  = false` sends nothing, as before.
- Effort by router tier. When a turn runs at the thinking level the shipped
  tier table gives the routed tier, turns routed to `c0` run at most at `low`
  and turns routed to `c1` at most at `medium`; `c2`, `c3` and the image tier
  are unchanged. A level is only lowered, never raised, and the model choice
  never changes. The pilot controller's per-turn level is capped the same
  way (it is the router's own pick). Left alone: `[llm] thinking`, an
  explicit model override, a route or model the user pinned with router
  control, and a tier level the operator set to something other than the
  shipped value. Lowered turns log `turn_runner.effort_by_tier`.
  `[agentos_router] effort_by_tier = false` keeps each tier's level (needed to
  keep a cheap tier at a level equal to the shipped one, since config files
  store the whole tier table).
- Proactive compaction. When a turn ends with the session's history at
  `[compaction] proactive_ratio` (default 0.70) of the compaction trigger and
  the session then stays idle for `[compaction] proactive_idle_seconds`
  (default 20), the session is compacted in the background with the same
  summarizer and persisted like an in-turn compaction (checkpoint, summary,
  `reset` record, notifications with phase `proactive_background`), so the
  next turn no longer waits for the summarizer. A turn that starts first
  makes the job persist nothing (and when it cancels a summary already in
  progress, the idle wait doubles for that session, up to 300 s, until a job
  completes); a job that has persisted is never cancelled, and one whose
  session was reset or truncated meanwhile is skipped without a failure
  notice; subagent and cron sessions are skipped; the
  in-turn check stays as the safety net. `[compaction] proactive = false`
  turns it off.
- Prompt caching: `[prompt_cache] ttl = "1h"` (env `AGENTOS_CACHE_TTL`) keeps
  Anthropic's cached system prompt and tool list for an hour instead of five
  minutes. Default unchanged (`5m`). (#3648)
- Ollama: the agent's context window is sent as `options.num_ctx`, capped at
  32k because Ollama allocates the whole window up front (Ollama's default of
  a few thousand tokens silently dropped the start of long prompts;
  `AGENTOS_OLLAMA_NUM_CTX` overrides it, larger or smaller), and `think` is sent when
  thinking is on for a model that supports it (Qwen 3, DeepSeek R1 / V3.1,
  gpt-oss with a level, Magistral). (#3648)
- Tool contract: tools can opt into `strict` (Anthropic `strict`, OpenAI
  `function.strict`) and set `additionalProperties`; `ToolChoice` is a typed,
  provider-neutral tool choice translated per provider, and
  `ChatConfig.parallel_tool_calls = False` maps to OpenAI
  `parallel_tool_calls` / Anthropic `disable_parallel_tool_use`. Existing tool
  payloads are unchanged. (#3648)
- Deferred tool loading. A request no longer carries every tool schema: 24
  rarely used builtins (audio generation, project and skill administration,
  `browser`, `x_search`, `http_request`, ...) are marked deferred. The system
  prompt lists them by name with a one-line summary under "Tools that must be
  loaded first", the new `tool_search` tool lists them too, and the model loads
  the ones a task needs; they stay loaded for the rest of the session,
  including after a restart, and a reset starts lean again. `skill_view` loads
  the tools a skill lists in `requires_tools` and says so, and calling a
  deferred tool before loading it returns an error that says how to load it.
  On a stock gateway a request drops from 63 to 40 tool schemas (about 14k
  characters less, ~12k net of the longer prompt, ~3k tokens per call). The
  spreadsheet/document builders and git tools stay loaded: deferred, the model
  took the shell instead. Policy still applies, and a surface narrowed by an
  allowlist defers nothing. `[tools] defer_loading = false` sends every tool
  again; `agentos context` honours it and reports the deferred count, also in
  `--json`. (#3648)

### Changed
- Approvals: when several `exec` / `background_process` calls of one batch
  need approval on the Web UI or the desktop app, all of them are now asked
  at once instead of each one only after the previous answer. The wait for
  the operator no longer holds the call's exclusive batch slot (the same
  applies to sandbox approval prompts). The commands still run one at a time
  and in the order the model asked for them, whatever order the approvals
  come back in: a later call gets ahead only as far as its own approval
  prompt, so a command that needs no approval never runs before an earlier
  one still waiting for the operator, and other exclusive tools wait for the
  earlier calls as before. The call's own timeout does not run while it
  queues to run after its approval, and a call whose batch ran out of time
  meanwhile times out without running. (The CLI's approve-then-retry flow is
  unchanged: each retry still runs as soon as its own approval is answered.)
- Compaction trigger calibration: the request-size estimate (chars / 4)
  over-counted 1.6-2x against provider-reported input tokens, so compaction
  fired far too early. Per provider and model, a running ratio of reported
  input tokens to the estimate now scales the estimate after two calls
  (clamped 0.7-1.25; logged on `agent.context_estimate_vs_provider` as
  `calibration_factor`). Usage the provider marks `"estimated": true`
  (OpenCAP) and requests carrying image or document blocks are not used as
  samples. `[compaction] estimate_calibration = false` keeps the
  raw estimate.
- Turn setup runs its independent reads concurrently: the external memory
  provider's recall, the session's project knowledge, the deferred-tool
  hydrate, the router's transcript read and the first-turn memory index warm
  now overlap instead of running one after another before the first model
  request. Results are applied in the old order, so the prompt is
  byte-identical. `[task_runtime] concurrent_turn_setup = false` restores the
  serial order.
- Memory-provider recall has a hard deadline, `[memory]
  recall_timeout_seconds` (default 1.5, was a fixed 3 s). A late recall no
  longer holds the turn and is no longer cancelled: it finishes in the
  background and stands in on the session's next turn if that recall is late
  too. A timeout logs `memory.recall_timeout`.
- The router's per-turn transcript read takes the newest 128 rows instead of
  the whole transcript, falling back to the full read only when that window
  lacks the last four user messages or an assistant reply; the result is the
  same. On an 1,800-row session this drops the read from ~63 ms to ~8 ms.
- Blocking file work no longer runs on the event loop: attachment building
  (PDF text extraction, base64 decoding, media reads) and the memory index's
  workspace scan and file reads (session-start sync and the 2-second watcher)
  run on worker threads, so one session's setup no longer stalls another's
  stream.
- The system prompt template is compiled once per process instead of on every
  turn (~8 ms of event-loop time per turn); edits to the template file are
  still picked up.
- Anthropic prompt cache now covers the whole conversation, not only the
  system prompt: breakpoints on the system prompt, the last tool definition
  and a rolling one on the last block of the last user message (at most four),
  so every tool-loop iteration reads the previous iteration's prefix from
  cache instead of paying for the full history again. `cache_mode = "off"`
  now sends no cache markers at all on this path. (#3648)
- Providers keep one pooled HTTP connection per provider instead of opening a
  new client (TCP + TLS handshake) for every request, and use split timeouts
  (connect 12 s, write 30 s, read = the request timeout; env
  `AGENTOS_LLM_STREAM_CONNECT_TIMEOUT_SECONDS` /
  `AGENTOS_LLM_STREAM_WRITE_TIMEOUT_SECONDS`). (#3648)
- Anthropic cache hints on OpenAI-compatible gateways come from a small
  table of gateways known to forward them. OpenRouter is the one entry: Claude
  models (`anthropic/...`) get the request-level `cache_control`, whose
  breakpoint advances with the conversation, as before. api.openai.com,
  DeepSeek, Gemini, Zhipu and local servers get none. (#3648)
- OpenAI (api.openai.com): requests carry a `prompt_cache_key` derived from
  the model, system prompt and tools, so turns sharing a prefix are routed to
  the same cache. Not sent to other OpenAI-compatible upstreams. (#3648)
- Tool calls: each result now reaches the chat as soon as its tool finishes
  instead of after the whole batch, so a fast `read_file` is shown while a slow
  `web_fetch` beside it is still running. When several calls in one turn stop
  for operator approval, every approval is waited on at the same time and each
  call is retried the moment its own approval is resolved; a denied call
  returns its denial without holding up the others. What needs approval is
  unchanged. The model still receives the results in the order it asked for
  them. Which tools may run side by side is now declared on each tool
  (`concurrency` = `parallel` / `keyed` / `exclusive`) instead of a hard-coded
  list of names in the engine; a tool that declares nothing, MCP tools
  included, still runs alone. Tools also declare `read_only` and
  `requires_approval` for upcoming use; nothing reads those two yet. Up to 8
  parallel calls run at once (was 6).
- Engine: the conversation is now an append-only transcript, so consecutive
  provider requests share a byte-identical prefix and prompt caches keep
  hitting. Every assistant row stores the exact provider-facing messages of
  its turn (new `transcript_entries.provider_messages` column, kind
  `agentos.provider_messages` v1): the input message, each assistant message
  with per-block `thinking` / `redacted_thinking` signatures and OpenRouter
  `reasoning_details`, and every tool call/result pair; the next turn replays
  it verbatim. Rows written before keep loading through the old
  reconstruction plus a one-time migration, and the flat display segments are
  still written for the UI. Nothing rewrites a message after it was sent,
  with one bounded exception: an oversized tool result is projected once,
  before its first request (the full output stays in the tool-result store),
  and when a turn ends its tool results and tool-call argument fields longer
  than `[compaction] history_tool_result_max_chars` (default `0` = 2% of the
  context window, clamped to 4k-12k chars) become head/tail plus the store
  handle for every later turn -- one cache write for that turn's tail, then
  byte-stable. The per-request aggregate projection, historical
  re-projection, argument re-sanitizing and three pairing-repair passes are
  gone (one pass at load, then only the new messages). The timestamp, skills
  list and request context are trailing text of the current user turn
  instead of being spliced in on every request; the request context is
  diffed per `## <title>` section, so only a changed section (memory recall,
  internal-event mode, plan mode, ...) is sent again, and session-frozen
  parts (workspace files, project knowledge, router control) moved into the
  cached system prompt. A follow-up queued while a turn runs is replayed
  after that turn. Replayed reasoning is no longer stripped on load except
  for models whose capabilities say they take none.
- Engine: one `CompactionService` replaces the five compaction paths
  (in-turn preflight, provider-overflow retry, T3-upgrade, before-turn DB
  preflight, emergency request-scoped trim). It triggers on the live request
  estimate against `context window x preflight_compact_ratio` (0.85), or the
  provider's own no-rewrite request budget when that is lower, before every
  provider call -- the first call of a turn included -- and never while a
  tool round is open; a provider that still reports an overflow invokes the
  same service. When the current turn alone would not fit, preflight does not
  summarize older history for nothing; the turn ends with
  `provider_request_too_large` only if the provider then refuses it. The result is always one summary exchange followed by the
  current turn verbatim (images, per-block thinking and tool pairs kept);
  only when the current turn alone does not fit are its oldest complete tool
  rounds folded in. The in-turn summary is an auxiliary side task
  (`compaction`: `[auxiliary.tasks.compaction]`, else the router's cheapest
  text tier, else `[auxiliary]` / `[llm]`), with no thinking and bounded by
  `[compaction] summary_timeout_seconds` (45 s); a timeout or failure falls
  back to a deterministic digest and logs its error type. A compaction that
  would take less than 10% off the request is not applied -- no durable
  rewrite, one `compaction.declined` log line, the request goes out as is,
  and the turn does not retry it at about the same size; when the system
  prompt and tools alone exceed the limit the reason is
  `fixed_context_too_large`, with a hint that the ratio or window is set too
  low. Manual `/compact`
  summarizes through the session's `LLMProvider` instead of raw HTTP. A durable checkpoint is
  recorded before any compaction rewrites stored rows; subagent and cron
  sessions (canonical `agent:<id>:subagent:<run>` keys included) skip it.

### Fixed
- Engine: a tool call still queued when a tool batch ran out of time could be
  started anyway (and killed a moment later) when the running call's own
  timeout fired first; the two expire at the same instant. It now times out
  unstarted like every other queued call. This was also the cause of the
  `test_batch_deadline_times_out_running_and_queued_calls` flake on Windows
  CI, which now uses a fake clock.
- Compaction fallback now always shrinks the history: the deterministic
  digest used when the summarizer fails is bounded to an eighth of the context
  window (one shared bound across chunks, a carried-over summary gets at most
  half), and a summarizer that raises or outlives its timeout falls back to
  that digest instead of failing the compaction. Before, a history of many
  short messages produced a digest as large as what it replaced and was
  declined, so the request was never reduced.
- Engine: the request right after an in-turn compaction lost most of its
  system prompt (the Skills and Local Toolchain sections, ~60% of it in a
  live session) because the compaction rebuilt the prompt without the
  per-turn pipeline steps; the next turn had the full prompt again, so the
  prompt cache missed twice. The summary is a message now, so nothing in the
  system prompt depends on compaction and the rebuild is gone: the system
  prompt stays byte-identical across a compaction.
- OpenAI-compatible usage split across chunks: OpenCAP sends the cache detail
  on the finish chunk and a trailing billing chunk without it (sometimes all
  zeros, sometimes after an `"estimated": true` chunk); only the last chunk
  was kept, so turns recorded input or cached tokens as 0 and the cache-break
  monitor logged false `prompt_cache.break_detected` warnings. Usage chunks
  are now merged (a zero or estimated value never replaces a real one), and
  the monitor skips responses whose usage carried no cache figure instead of
  reading them as a cache break. (#3648)
- Anthropic extended thinking: every thinking delta of a response was joined
  into one block with only the last signature, and `redacted_thinking` blocks
  were dropped, so replaying a multi-block response was a signature mismatch.
  Each `thinking` / `redacted_thinking` block is now kept with its own
  signature or data (`DoneEvent.thinking_blocks`) and replayed unmodified, in
  order. Stored single-block thinking still loads. (#3648)
- OpenRouter reasoning: `reasoning_details` were parsed for display but never
  sent back, so Claude, GPT, Gemini and GLM via OpenRouter lost their
  reasoning (and signatures) across tool calls. They are now merged per block
  (`DoneEvent.reasoning_details`) and re-sent verbatim on the assistant
  message, only when the next request goes to the model family that produced
  them (a router or `/model` switch drops them rather than handing one
  vendor's signed reasoning to another). (#3648)
- A model stream that went silent after it had started hung until the
  per-iteration timeout (30 min by default). It now ends after 120 s without
  data (`AGENTOS_LLM_STREAM_IDLE_TIMEOUT_SECONDS`, `0` disables) with a
  retriable `stream_idle_timeout` error; the watchdog starts at the first
  streamed event, so a slow first token is not affected. (#3648)
- A stream cut in the middle of a tool call's arguments ended the turn with
  an incomplete tool call (Anthropic) or ran the call with truncated
  arguments (OpenAI-compatible). The provider now retries such a stream once,
  transparently, as long as no text was streamed yet; otherwise it reports
  the interruption instead of retrying and duplicating output. (#3648)

## [2026.10.13] - 2026-10-13

### Added
- Suggested next prompt. When a turn finishes, the chat input in the web
  console, the desktop app and `agentos chat` shows the message the user is
  most likely to send next as grey placeholder text; `Tab` takes it into the
  input and `Enter` sends it. Clients ask for it through the new
  `chat.suggestNext` RPC, answered by the auxiliary model (task
  `suggest_next`, preferring the router's cheapest text tier) from the last
  exchange. Errored or aborted turns get none and cost no call, and answers
  are cached per reply so clients sharing a session share one call. On by
  default; `[sessions] suggest_next = false` turns it off.

### Fixed
- Providers: a 429 that said `Retry-After: 2` failed over to another model at
  once -- losing the prompt cache and changing the cost -- and three of them
  marked the primary provider down for a minute. The providers threw the
  response headers away with the error, so nothing downstream knew the wait
  was two seconds. Anthropic, OpenAI-compatible (OpenRouter, DeepSeek, ...),
  OpenAI Responses and Ollama errors now carry the hint (`Retry-After` as
  seconds or an HTTP-date, `retry-after-ms`, or the OpenAI / Anthropic
  rate-limit reset headers, clamped to 0-300 s). A rate limit or overload
  whose wait is at most 30 s is slept out on the same model, counting against
  the provider retries, and fails over only once those are spent; it no longer
  counts toward the circuit breaker. Longer or missing hints behave as before.
  (#3646)
- Anthropic provider: Claude 4.6 and newer (Opus 4.7/4.8, Opus 5 / 5.5,
  Sonnet 5 / 5.5, Fable, Mythos) were sent `thinking: {type: enabled,
  budget_tokens}`, which those models reject with HTTP 400; only the two
  4.6 ids got adaptive thinking. The provider now picks the thinking mode
  from a per-family capability table: adaptive thinking plus
  `output_config.effort` (mapped from the thinking level) for 4.6+,
  `budget_tokens` only for Haiku 4.5 / Sonnet 4.5 / Opus 4.5 and older, and
  no `temperature` for the models that reject sampling parameters. The
  known-model list gains the current Claude 5 ids (#3640).
- Tools: a builtin tool's `ToolError("file not found: …")` reached the model
  as "The tool failed with an internal error", so it could not correct
  itself. Plain `ToolError` messages now reach the model after secret
  redaction and a 2000-character cap; `SafeToolError` is unchanged and
  unknown exception classes still get the generic line (#3642).
- Engine: the selector fallback wrapper held back every tool-use, thinking
  and heartbeat event until the first text delta, so a tool-only or
  reasoning-heavy response did not stream at all and idle watchdogs could
  fire on a healthy call. Events are now forwarded as soon as the provider
  shows any sign of life; transparent failover still happens only for an
  error that arrives before any content (#3643).
- Engine: the context-overflow estimate ran after the response had been
  streamed and, when compaction could not help, re-issued the provider
  call, duplicating the text and tool calls already emitted. The estimate
  and preflight compaction now run before each provider call, only over
  messages the model has already seen, and a streamed response is never
  replayed (#3644).
- Providers: stop reasons are normalized. Each provider reported why it
  stopped in its own words and the turn loop only knew OpenAI's `length`, so
  an Anthropic `max_tokens` never triggered the output-limit continuation, a
  safety `refusal` looked like a normal reply (or, with no text, an empty
  response that was retried and failed over to another provider), and a
  `pause_turn` ended the turn early. Every provider now maps onto one set
  (`end_turn`, `max_tokens`, `tool_use`, `stop_sequence`, `refusal`,
  `pause_turn`, `unknown`) and keeps the wire value as `raw_stop_reason`.
  A refusal (Anthropic `refusal`, OpenAI `content_filter`) ends the turn
  with the text written so far, no retry and no failover, and a
  `provider_refusal` warning naming the safety category; a paused turn is
  resumed up to 3 times. The decision log (schema 15) records `stop_reason`
  and `refusal_category` (#3641).
- MCP: two servers exposing a tool with the same name no longer overwrite
  each other. The first server to connect (config order at startup) keeps
  `mcp_<tool>`; the later one is registered as `mcp_<server>_<tool>` and the
  gateway logs which server got the long name. `mcp.status` now returns a
  `toolMap` from registered name to the server's tool name. A result the
  server flagged `isError` reaches the model as a failed tool result quoting
  the server's text instead of looking like success, and a timeout is an
  error too. MCP output is now wrapped in the `<untrusted>` envelope and
  budgeted as external content, like `web_fetch` (#3645).
- Desktop and web console: code blocks in chat were washed out on the light
  theme. The shared markdown renderer always loads highlight.js's
  `github-dark` token colors, so on the light theme's white panel plain code
  and strings fell to about 1.5:1 contrast. The light theme now swaps in
  GitHub's light token palette, the desktop draws plain code in the theme
  foreground, and the web console gives light-theme code blocks a near-white
  panel instead of the dark-mode gray mix.
- Desktop: compact dollar figures (Markets liquidity, TVL, compact balances)
  read "$131.0K" under Node 22 and "$131K" under Node 24, because the
  compact currency formatters left `minimumFractionDigits` to the engine's
  default. Both now pin it to 0, so round figures print without a trailing
  `.0` everywhere and the desktop test suite passes on either Node.

## [2026.10.11] - 2026-10-11

### Fixed
- Desktop: the Bankr LLM Gateway provider tile in Settings → Providers (and
  the setup wizard's provider step) showed a generated "BL" monogram instead
  of Bankr's mark. `ProviderLogo` now draws the Bankr symbol the Skills tab
  already bundles.

## [2026.10.9.post1] - 2026-10-09

### Fixed
- Desktop: the ask_user question card and the exit_plan_mode plan card drew
  their icons at the full width of the card. The shared transcript renderer
  builds those glyphs as bare `<svg viewBox>` elements and leaves sizing to
  the stylesheet, and the desktop skin never gave them a box: the question
  mark filled the card, every option grew a card-sized tick, and with no
  column for the option text the label ran into its description ("Bankr
  wallet only0x6be0…") and the header chip into the question. The desktop
  skin now sizes every card glyph, draws the radio/checkbox indicator, and
  lays out the header chip, option text and answered line; a test reads both
  renderers and fails when they emit a class the skin does not draw.

## [2026.10.9] - 2026-10-09

### Fixed
- Telegram: `render_telegram_html` emitted interleaved HTML for emphasis runs
  that overlap rather than nest, and paired a `**` closer with the wrong
  opener. The six emphasis passes are independent `re.sub` calls over text
  that already carries tags -- the link pass parks `<a href=...>` before any
  of them -- and a `.+?` spans those happily, so a delimiter inside an
  element paired with one outside it: `**a*b** *i*` rendered as
  `<b>a<i>b</b> *i</i>`. Telegram refuses that with `400 Bad Request: can't
  parse entities`; two send paths retry as plain text and lose all
  formatting, and `edit()` and the document caption have no retry at all.
  #2032 reported this for `***`/`___` and was fixed with a pre-pass for those
  two spellings only. A match whose span straddles a tag is now not a match,
  and the closer is left available to an opener that can reach it. Separately,
  a lazy `.+?` pairs the nearest *closer* with the *first* opener where
  CommonMark pairs each closer with the nearest opener before it, and the
  asterisk-italic pattern guarded only one end of a delimiter run: `Use
  **/*.py to match **all** Python files` came out
  `Use <b>/<i>.py to match *</i>all</b>`, and `f(*args, **kwargs)` came out
  `f(<i>args, *</i>kwargs)`. Both now render verbatim, as CommonMark does.
  A sweep over 17576 three-atom inline combinations produced 1615 interleaved
  results before and none after. (#3543)
- CLI: on Windows, a copy-pasteable hint for a path with a space that ends in
  a backslash broke the pasted command. `C:\Agent OS\` was quoted as
  `"C:\Agent OS\"`, and MSVC-style argv parsing reads that trailing
  backslash as escaping the closing quote, so the quote never closed and the
  rest of the line was swallowed into the path. `quote_cli_arg` now doubles a
  run of backslashes before the closing quote, as `subprocess.list2cmdline`
  does. (#3210)
- Telegram: a table label written as a code span had its contents edited. A
  cell reading `` `2**8` `` reached the reader as `28`, and `` `a*b*c` `` as
  `abc`, in a row whose value column says something else. `_plain_inline`
  parked links and backslash escapes, then removed every backtick and ran
  the marker passes -- so by the time those ran, nothing said the text was
  code, and a matched pair of markers inside the span was stripped out of
  it. `_render_inline` has never had this: it parks code spans first and
  restores them last. `_plain_inline` now does the same, through the same
  `_replace_code_spans`, which takes how to render a span so the HTML path
  can keep `<code>` while the plain-text path gets the content itself --
  one implementation of the backtick-run and escape rules for both. (#3586)
- Skills: `ai-video-script` stated two defaults (3 and 5) and two ranges
  for `N_SHOTS`; it now says one of each (#3625). `gmgn-token` recommended
  `--order-by last_active_timestamp`, which the API rejects with HTTP 400
  (#3626). `gmgn-portfolio` documents the `portfolio profits` sub-command
  (#3627).
- Docs: install hints no longer ask for a nonexistent `mcp` extra — the MCP
  SDK is a core dependency (#3623) — and the interactive provider example
  points at `agentos configure provider` (#3624).

## [2026.10.6] - 2026-10-06

### Added
- Trading: **markets** — `agentos trade markets NVDA` lists every pool a
  token trades in, on every DEX the chain has, in two sections: tokens
  *priced in NVDA* (the Bankr, Pons and long.xyz launches that use a Stock
  Token as their quote asset, `AI/NVDA`) and *NVDA priced in* USDG or WETH.
  Each row has TVL, 24 h volume, price, price in the token, age, launcher and
  a `uni` flag for pools the Uniswap route can use; a Stock Token's card
  carries its Chainlink oracle price and each base pool's premium against
  it. Lookalikes that borrow a Stock Token's name are hidden and counted
  (`--lookalikes` shows them), `--min-tvl` sets the floor, `--deep` reads
  200 pools instead of 100. Defaults to Robinhood Chain; read-only and open
  to agents. Gateway method `trading.markets`; chat card
  `application/vnd.agentos.markets+json`; desktop Markets tab in the BOOK
  and the full desk with a Swap button that fills the ticket. Contract:
  `docs/markets.md` (#3619).
- Trading: **Stock Tokens can be swapped.** The aggregator (0x) refuses the
  29 Robinhood Stock Tokens for legal reasons; a pair with a Stock Token now
  routes through the Uniswap Trading API when a Uniswap key is configured,
  and a `token_not_tradeable` answer is retried once through Uniswap or
  re-raised with that hint. `UNIVERSAL_ROUTERS` is a per-chain set that
  includes Universal Router v2.1.2 on Base and Robinhood Chain — the chain
  had no router pinned, and Base pinned only v2.0, so every Uniswap swap was
  refused on both (#3619).
- Trading: **brackets** — `agentos trade protect ETH --tp +20% --sl -10%`
  is a take-profit and a stop-loss on one position as one object: two price
  triggers that know each other, so when one fills the engine stops the
  other and nothing fires into an empty wallet. `--trail 10` makes the stop
  trail, `--tp-pct 50` sells half at the take-profit and keeps the stop on
  the rest, `--alert` watches a range and only notifies. One approval for
  both legs, one card, one Missions row with Pause / Sell now / Stop;
  `trade bracket list|show|approve|reject|pause|resume|stop|fire` round it
  out. Gateway methods `trading.bracket.*`. Contract: `docs/brackets.md`
  (#3618).
- Trading: **price triggers** — `agentos trade trigger create ETH --sell --pct
  50 --below 3800` is a stop-loss the engine watches and fires by itself;
  `--above` makes a take-profit, `--trail 10` a trailing stop 10 % under the
  peak since arming, `--buy --usd 50 --below 3500` buys the dip and `--alert`
  only notifies you. Prices are absolute or a percent of the price now
  (`--below -10%`, `--above +15%`), the condition must hold on two checks in
  a row, and a fire is one ordinary swap order under the usual guardrails;
  `--for 7d` lets it expire unreached. From an agent a trigger parks as
  `awaiting_approval`; `trigger list|show|approve|reject|pause|resume|stop|fire`
  round it out, and each `--json` command publishes an
  `application/vnd.agentos.trigger+json` card. Gateway methods
  `trading.trigger.*` (create/get/list agent-callable, the rest
  operator-only). Contract: `docs/triggers.md` (#3615).
- Desktop app: Settings › Environment, the Web UI's Environment screen in the
  app. It lists every variable the gateway, providers and skills read,
  grouped by category with set, missing and shadowed counts, a search and
  filters, and sets, replaces, imports, reveals (confirmed, auto-hidden after
  30 seconds) and removes them through the same `env.*` RPCs. **Add
  variable** stores a custom one in `~/.agentos/.env`.

### Fixed
- CLI: every `agentos trade` error dropped its `details` (the ambiguous-symbol
  candidates, for one) because the gateway client read `error.data` while the
  gateway sends `error.details` (#3619).
- Trading: Stock Token detection tolerates CoinGecko's 60-character name
  truncation (`… • Robinhood Toke`), so IBM and SPYD are flagged too (#3619).

## [2026.10.4] - 2026-10-04

### Fixed
- Chat (desktop and web console): the first message to a session could fail
  with "Send failed: session_key conflict", and sending it again worked.
  New chat stamps a `new_chat` intent for the first send of its fresh key, but
  the chat view stays mounted across sessions and nothing dropped the intent
  on a switch. Opening another session before sending -- one from the
  sidebar, or a project folder's New chat, which creates its row before it
  navigates -- sent `new_chat` to an existing key, which the gateway rejects.
  The intent is now bound to the new chat's own session and dropped when the
  view moves to any other. (#3612)
- Redaction: `PGPASSWORD`, `MYSQL_PWD` and `REDISCLI_AUTH` went through an
  `env` dump verbatim while `DB_PASSWORD` beside them was masked. Names are
  matched on segment boundaries, and these do not produce the segment the
  vocabulary holds: `PGPASSWORD` is one all-caps run with no separator and no
  case boundary, so it stays a single segment and `password` is never found
  inside it, while `MYSQL_PWD` and `REDISCLI_AUTH` split into `pwd` and
  `auth`, neither strong enough alone to add as a segment. All three are the
  documented password variable for their client -- libpq, mysql and
  redis-cli -- and `env` is exactly the output the assignment pass is turned
  on for. They are now matched as whole names. `PGPASSFILE`, which holds a
  path rather than a secret, is deliberately not, and the file it names has
  had a rule of its own since #2620/#2721. (#3608)
- Redaction: a credential in a URL query string -- `?api_key=…`,
  `&access_token=…`, `&password=…` -- was never masked, although the
  *userinfo* of the same URL is (#3432). The name-driven pass recognises all
  three names; what it could not do is reach them. `_ASSIGNMENT_RE` matches a
  URL's own `scheme:` first, with the rest of the URL as its "value", and
  since `https` is not a credential name the span is returned unchanged --
  and consumed, so the query parameters inside are never examined. A pass of
  its own now masks a credential-named query parameter before the assignment
  pass runs, stopping its value at the next `&` so one parameter cannot
  swallow the next. It is under the same gate as the assignment pass, so it
  inherits that policy rather than widening it: off for source files and for
  an arbitrary command's output. (#3607)
- Browser tool: the newest-Node sort added with the PATH fallback (#3604) was
  a no-op for fnm, so an older Node's `agent-browser` could win. `_version_key`
  read the version from the directory above the leaf, which is right for nvm
  (`.../versions/node/v24.16.0/bin`) and wrong for fnm
  (`.../node-versions/v24.16.0/installation/bin`), where the parent of `bin`
  is `installation` -- every fnm candidate keyed to `()`, so the sort had
  nothing to order by and `glob` order decided. The version is now taken from
  whichever path component parses as one, searched from the right, so both
  layouts order newest first. (#3606)
- Identity: a workspace bootstrap file (`AGENTS.md`, `SOUL.md`, …) saved with
  a byte-order mark reached the system prompt as one. `identity.workspace`
  read them as plain `utf-8` with `errors="replace"`, while the other two
  readers of user-authored Markdown already honour a mark -- `SKILL.md` since
  #2697 and knowledge-base ingest since #2670. PowerShell 5's `Set-Content
  -Encoding UTF8` writes a UTF-8 BOM, which prepended `﻿` to the first
  character; its `>` and `Out-File` write UTF-16, which decoded -- without
  failing, because of `errors="replace"` -- into interleaved NULs and
  replacement characters, so the agent was handed unreadable text where its
  operating rules should be, at twice the length against the bootstrap
  budget, crowding out the files after it. The rule now lives once, in
  `agentos.text_encoding`, which `memory.ingest` also delegates to; the probe
  reads four bytes rather than two, so UTF-32 is no longer read as UTF-16.
  `errors="replace"` is kept, so a genuinely undecodable file still degrades
  rather than failing a session. (#3587)
- Browser: a gateway started by the desktop app, launchd or systemd now finds
  an `agent-browser` installed with `npm install -g` under nvm, fnm, Volta,
  pnpm, Bun or Homebrew. Those launchers pass a bare `PATH`, so the binary was
  invisible and the tool reported "The browser engine is not available" on a
  machine where it was installed. `browser.binary_path` still wins when set.
- Browser: the tool is now hidden from the model when the engine is missing
  or `browser.enabled = false`. The turn runner dropped the browser capability
  when it built the tool surface, so the model was offered `browser` anyway and
  spent a call on the "not available" error before falling back.

## [2026.10.3] - 2026-10-03

### Added
- Desktop: a status item in the macOS menu bar, so the app reads as the
  always-on thing it is (the gateway, DCA mandates and scheduled jobs keep
  running after the last window closes). The menu shows the gateway's state
  and endpoint (or its error), approvals waiting, the next DCA buy with a
  countdown and replies in progress, and offers Open AgentOS, New Chat,
  Start / Stop / Restart Gateway (managed mode), Settings and Quit, all of
  which work with the window closed. While approvals wait, their count sits
  beside the icon. The icon is a monochrome template that follows a light or
  dark menu bar; Settings › Behaviour › "Show in menu bar" turns it off.
- Desktop: Touch ID before money or keys move. Settings › Security ›
  Confirm with Touch ID: Off (default), High-risk approvals, or Every
  approval. When on, approving an order (swaps, sends, multisends, revokes,
  LP writes) or a DCA mandate asks for a fingerprint first, from the desk's
  card, the BOOK, the Trading tab or a chat DCA card, and Export private key
  and Remove wallet always ask. A cancelled or failed prompt sends nothing
  and leaves the card live; the setting stays editable without the sensor,
  so a closed lid never locks anyone out (#3596).
- Desktop: Quick Ask. A global shortcut, ⌥ Space by default, opens a small
  Spotlight-style prompt over whatever app is in front. Return sends the
  question to a new chat and ⌥ Return to the chat the window was on; AgentOS
  comes forward on that session with the reply streaming. Escape or clicking
  away closes it without sending and keeps the text. Settings › Behaviour
  turns it off or moves it to ⌃ Space or ⌘⇧ Space, and says so when another
  app already holds the key; Settings › Shortcuts lists it. The prompt has no
  gateway connection of its own: the text goes to the main window over IPC,
  and a question asked while the gateway is down is sent once it is back.
- Skills: an operator install policy. `[skills.install_policy]` runs a command
  of your choosing against every hub skill while it is still in quarantine,
  on install and on update, and the command answers allow, warn or block. It
  speaks OpenClaw's `security.installPolicy` protocol v1, so
  `clawscan openclaw-install-policy` (SkillSpector, Tencent AIG, Cisco, Snyk)
  plugs in unchanged. It fails closed: a missing command, a nonzero exit, a
  timeout or malformed output blocks the install, and `--force` answers a
  `warn` but never a `block`. Off by default.
- Skills: the registry's security verdict is honoured. ClawHub scans what it
  hosts and publishes the result; AgentOS dropped it and relied on its own
  pattern scan alone. An install now refuses a skill ClawHub marks
  `suspicious` unless forced, refuses one marked `malicious` outright, and
  records the verdict in the lockfile. Search results and `skills.list` carry
  `registry_verdict`, and search results carry the third-party scanner
  statuses ClawHub relays as `upstream_scanners`.

### Fixed
- Desktop: clicking a trade notification now opens the desk on that order; the
  main process dropped the `trading` target (and folded the trade kinds into
  `test`) when validating the renderer's request (#3600).
- Memory and skills: two line counters outside `agentos.tools` still used
  `str.splitlines()`, which breaks on eleven characters where the rest of the
  toolchain breaks only on a newline (#3176). `memory.embedding.chunk_text`
  numbers the chunks it indexes, and those numbers are persisted and shown to
  the user -- `rpc_memory` returns them as `startLine`/`endLine` and
  `agentos memory search` prints them -- so a form feed or a lone carriage
  return anywhere in a file offset every chunk after it against a grid no
  other tool uses, and a search result pointed at a range `read_file` opens
  somewhere else (#3585). `skills.outline.parse_sections` reads a `#` after
  one of those characters as a heading and invented a section, which is the
  very thing the fence guard beside it exists to prevent (#3588). Neither
  module could import the helper where it lived, because `agentos.tools`'s
  `__init__` registers every builtin tool and so imports memory and skills
  straight back, so the line rule moved to `agentos.lines`;
  `agentos.tools.builtin._lines` re-exports it and every existing import
  keeps working.
- `apply_patch`: a patch adding a line whose content carries a form feed, a
  vertical tab, a lone `
`, NEL or U+2028/9 was rejected outright with
  `Invalid line in '*** Add File: ...' block (expected a '+' prefix)`, naming
  a line the caller had in fact prefixed. `_parse_patch` split the patch text
  with `str.splitlines()`, which breaks on eleven characters, so a `+` line
  was cut in two and its tail read as a stray directive. #3176 settled the
  newline-only rule for this toolchain and gave `_updated_text` the
  `split_lines_keepends` helper for the file being patched; the patch text
  itself was not converted. A form feed is the conventional page break in a
  Python source and a lone `
` arrives in captured output, so this made
  that content undeliverable through `apply_patch`, with an error that
  pointed nowhere because the character is invisible. (#3570)
- Artifacts and attachment downloads: a filename longer than 160 characters
  lost its extension. Both sanitisers cut with `name[:160]`, and the
  extension is the last thing in the string, so it was the first thing gone
  -- a 161-character `.pdf` came back `.pd`, 163 came back `.`, and 171 came
  back with no suffix at all. `_safe_download_name` is handed straight to
  `FileResponse(filename=...)`, so that is the `Content-Disposition`
  filename: the browser saved a file the OS could not open by
  double-click, with the bytes intact. Both now trim the stem and keep the
  suffix, through one `attachment_refs.truncate_filename` helper. A "suffix"
  over 16 characters or containing a space is a name with a dot in it rather
  than an extension and gets no protection, so a pathological tail cannot
  eat the budget. (#3569)
- Decision log: `build_intent_summary` wrote a password embedded in a URL to
  the log verbatim. It ran four patterns of its own and none reached one --
  `_URL_RE` only matches `http(s)`, `_SECRET_ASSIGN_RE` needs a `name=value`,
  and `_LONG_SECRET_RE` needs a long bare run that a real password is not --
  so `postgres://user:pw@10.0.0.7:5432/app`, `redis://:pw@host`,
  `amqps://svc:pw@rabbit` and `wss://bot:pw@gw` all went to disk unmasked.
  What hid it is that a DSN whose host is shaped like a mail domain was
  swallowed by `_EMAIL_RE` and came out `[email]`: accidental coverage that
  held only for that spelling, not for an IP, a bare service name or a port.
  The summary now uses the structural `<scheme>://[user]:password@host` match
  `redact.py` settled in #3432, exposed as `redact.mask_url_userinfo` so there
  is one definition rather than a fifth private regex here, with the log's own
  `[secret]` marker. A reference rather than a literal (`${PGPASSWORD}`) is
  still left alone. (#3568)
- Trading: a wallet token whose DexScreener pair priced it but carried no
  liquidity figure -- `liquidity.usd` absent, or non-finite and read as
  `None` since #3503 -- was auto-hidden as junk, because `TokenCurator` read
  the missing figure as zero, and the daily re-check kept it hidden. A
  missing figure is now no verdict, the same as an unreachable price source:
  the token is left as it is and asked about again, as
  `TradingService._visible_price` already reads the field. A token with no
  pair at all is still hidden, and a reported figure below the floor still
  hides it. (#3561)
- `title-card-image` skill: `render.py`'s auto-shrink refused to write an
  off-canvas image when the text was too *tall* at the minimum font size
  (#3375) but silently wrote a clipped one when it was too *wide* -- exit 0,
  nothing on stderr, and a PNG whose headline has its first and last
  characters sliced off at the canvas edge, which the caller then feeds
  straight to video-still-animator. `_fit_font` stopped at the floor whether
  or not it got there and the result was drawn on trust; it now reports
  whether it fitted and the write is refused the same way the height path
  refuses, with the same wording. Reaching the floor takes a token the
  wrapper will not break -- a URL, a hashtag, a long compound -- at an
  ordinary card size: a 104-character URL clips at any `--width` of 570 or
  below. Two smaller things in the same code: the width loop's `while size >
  12` could leave the size at 11, under the floor its own message quotes and
  under what `fit_stack_to_height` assumes, so both now use one
  `SHRINK_FLOOR` constant; and an unloadable `--font` warned once per shrink
  step rather than once. (#3546)
- Email: `html_to_text` mangled an HTML-only mail part before the agent read
  it as the sender's message. Only `br`/`p`/`div`/`tr`/`li` ended a line, so
  every other block element was deleted with nothing in its place -- a
  heading fused with the paragraph under it (`Quarterly ReportRevenue is
  up.`) and a table row's `<td>` cells fused with each other (`NameAlice`)
  while `</tr>` broke the rows correctly, which is the common case because
  HTML mail is mostly tables. `_HTML_TAG_RE` also stops at the first `>`,
  which inside a comment ends nothing, so the tail of `<!-- a > b -->`
  survived as body text; and only `script`/`style` were dropped, so
  `<title>` was delivered as the first words of the body. Block-level
  closers now end a line, `</td>`/`</th>` separate with a tab so a row stays
  on one line, comments are stripped before tags, and `head`/`title` are
  dropped with `script`/`style`. (#3545)
- Telegram: a reply containing non-BMP characters -- emoji, mathematical
  letters, CJK extensions -- was sent as one over-long message and rejected.
  Telegram counts a message's 4096-character cap in UTF-16 code units, the
  same grid its entity offsets use and that `_slice_utf16` already indexes
  on, but the splitter measured the cut with Python `len`, which counts code
  points. Every non-BMP character was one there and two on the wire, so a
  2500-emoji reply measured 2500 against the cap and arrived as 5000 units;
  Telegram answered `message is too long`, and no send path retries that --
  the `parse entities` fallback does not cover it, and `edit()` and the
  `sendDocument` caption path have no retry at all -- so the reply was
  dropped rather than split. Both the rendered-HTML and the raw-text
  (explicit `parse_mode`) measures now count UTF-16 code units, the way the
  MS Teams adapter's `_measure_activity_text` already does for its own cap
  (#2433). Pure-BMP text splits exactly where it did before. (#3547)
- Redaction: a `.netrc` or `.pgpass` read with a Windows-native path
  (`type C:\ProgramData\pg\.pgpass`, or the same under a user profile) had
  its password emitted to the model verbatim, while the POSIX spelling of
  the same read was masked.
  `_credential_file_formats_in` tokenised the command with a bare
  `shlex.split`, which runs in POSIX mode and reads `\` as an escape, so the
  operand collapsed to `C:ProgramDatapg.pgpass`, no basename matched the format map
  and the `.netrc`/`.pgpass` rule from #2620/#2721 never ran -- the one rule
  that can see a password those formats carry positionally. It now uses
  `_command_operands`, the helper in the same module written for exactly this
  and already used by `reads_credential_file`, which was answering `True` for
  the very commands the format lookup came back empty for. (#3544)
- Skills: installs from ClawHub recorded no version, author or licence. The
  detail endpoint nests the row under `skill` beside `latestVersion` and
  `owner`, and the parser read the top level.
- Sessions started from a channel (Telegram, Slack, Discord, …) are now
  named from their first message, like WebChat and desktop-app sessions,
  instead of keeping their short id in the sidebar. Channel dispatch never
  called the session titler, which only ran on `chat.send`. The same rules
  apply: a name a person chose is never overwritten, and
  `[sessions] auto_title = false` turns it off.
- Release: the Mac app could not be packaged for a `.postN` release whose
  day has one digit. electron-builder validates `package.json`'s own
  version as loose semver before the workflow's version override applies,
  and `2026.10.1.post1` does not parse. Earlier `.postN` releases got
  through only because loose parsing misread a two-digit day as a
  prerelease (`2026.9.29.post1` as `2026.9.2-9.post1`). The release workflow
  now swaps the semver twin (`2026.1001.1`) into the checkout's
  `package.json` for the electron-builder call only and restores the
  CalVer right after, which the signed-bundle check reads back; the app
  still carries the CalVer.

## [2026.10.1.post1] - 2026-10-01

### Fixed
- Release: the Windows release job deleted the signed Mac build from the
  GitHub release. Before uploading, it removed every asset named
  `AgentOS-*`, which also matched the desktop job's `.dmg`, `-mac.zip` and
  `.blockmap` files, so whenever the desktop job finished first only
  `latest-mac.yml` was left and the app's auto-update pointed at missing
  files (as on v2026.10.1). It now removes only its own Windows zips, wheel
  and checksums, and its asset check accepts the desktop job's files.
- Desktop: a bootstrap log the app could not open or write (its folder
  removed, a full disk) raised an unhandled stream error in the main
  process. The log is forensic only, so it is now dropped instead.

## [2026.10.1] - 2026-10-01

### Added
- Desktop: the chat composer has the web console's Run modes popover (the
  sliders button left of the paperclip): the session's execution mode
  (approval prompts / bypass, with the global default shown), the Pilot
  Router switch, the plan mode switch and the session's token usage. Before,
  the app had no session execution-mode override or usage readout at all,
  and plan mode was reachable only by typing `/plan`. Visual effects is left
  out on desktop, which never shows the router animation strip. (#3548)

### Fixed
- `title-card-image` skill: `render.py`'s auto-shrink only checked the
  rendered text against the canvas *width*; the stacked headline/subtitle
  lines' total height was never checked, so text that wrapped into enough
  lines rendered its top (and/or bottom) lines completely outside the
  canvas -- invisible -- while the script still reported success. The
  shrink now also fits the stacked height, to a safe area (88% of the
  canvas, matching the existing width margin) rather than 100% of it, since
  a glyph's real drawn extent (descenders like "p"/"g"/"y") can reach below
  what the nominal font size accounts for. If even the smallest font size
  (12px) still overflows, the script now prints an `Error:` to stderr,
  exits non-zero, and writes no file, instead of silently reporting success
  with lines rendered outside the image. (#3375)
- `gmgn-wallet-analysis` skill: a wallet whose 7-day cost basis is zero (it
  sold from a position bought before the window, without buying anything
  new) has an undefined 7d ROI, not a zero one — `stats_roi` already
  returned `None` for this, and `m["form"]` already read it as "cannot
  tell". `pnl_level` was the one place that defaulted the `None` to `0.0`,
  which fed a confident P3-tier "style" label ("has not turned into
  anything") into the report — contradicting the "cannot tell" gate a few
  lines below it, even when the wallet's 7d realized profit was a large
  positive number. `pnl_level` (and the `style_title` label it feeds) now
  reports no style rather than a fabricated one when `roi_7d` is `None`.
  (#3378)
- Windows portable: `agentos upgrade` prints `python -m ensurepip`, then
  `python -m pip install --upgrade "use-agent-os[recommended]"`, instead of a
  pip command that fails in a venv built without pip (#3480).
- Security: a password in a URL's userinfo is masked whatever the scheme.
  Redaction only knew `http(s)` and five database schemes, so
  `wss://user:pw@gateway`, `ftp://`, `ssh://`, `smtp://`, `ldap://`,
  `clickhouse://` and the rest reached the model verbatim; the web tool's
  payload guard had the same gap. One anchored, scheme-agnostic pattern now
  backs both, and stays linear on long base64/hex runs. A base64 password
  with a `/` in it and a kilobyte-long one (an RDS IAM token) are still
  masked, while a port followed by a path
  (`http://localhost:5173/@vite/client`) is left alone (#3432, takes over
  #3437)
- CLI: the terminal chat renderer consumes a backslash before ASCII
  punctuation instead of printing it and applying the emphasis it escaped
  (`\*not italic\*`), and closes a code span only on a backtick run of the
  opener's length. Emphasis is paired the way CommonMark pairs delimiter
  runs, so nested spans print no delimiters -- `**Note: this is
  *important***`, `*italic with **bold** inside*`, `~~struck with *italic*
  inside~~` -- a table cell holding them stays aligned, and `2 * 3 * 4` is
  no longer italicised. Nothing inside a code span is unescaped, so a regex
  or Windows path in inline code (`^\[\d+\]$`, `C:\Program Files\(x86)\`)
  keeps every backslash, and a line, code span or table cell ending in
  backslashes prints each one once (#3426, takes over #3436)
- xlsx skill: `set_cell` and `create_xlsx` wrote an ISO timestamp with a `Z`
  or `+HH:MM` suffix as an offset-aware datetime, which openpyxl rejects in
  the middle of `wb.save()`. The run died with a traceback and left a
  truncated zip behind -- and with `--out` pointing at the input, the
  caller's workbook was gone. The offset is now dropped (Excel has no
  timezone type; the wall-clock time is stored), and both scripts save to a
  temp file beside the destination and move it into place only once the save
  has succeeded, keeping a symlink and the file's mode (#3487, takes over
  #3492)
- Trading: a `NaN`, infinite or negative price from the feed made the swap
  guardrail return `allow`, so an agent swap skipped the approval threshold
  and the daily cap, and a `NaN` price impact skipped the impact ceiling.
  Such a price now reads as unpriced and such an impact as unknown, and both
  wait for you, as a missing one already did (#3503, takes over #3507)
- Trading: a vault password with leading or trailing whitespace -- a pasted
  trailing newline, most often -- never auto-unlocked. `setup` stored it
  verbatim and the auto-unlock read it back stripped, failing silently.
  Auto-unlock now tries the stored password as written first, so existing
  vaults open without being set up again (#3504, takes over #3508)
- Discord, Telegram and MS Teams: a fenced code block streamed past the
  message cap lost four characters and its reopening fence at every
  rollover, so text vanished mid-identifier and the messages after it
  rendered as prose. The consumed-offset splitter Slack got in #3304 now
  lives in `channels/_util.py` and all four adapters share it; Telegram's
  flood fallback also reopens (or not) the block the open message actually
  ends in (#3505, takes over #3509)
- `video-merger` skill: fade transitions no longer break on short clips or
  when turned off. The transition is capped at half the clip (or chunk)
  duration, so a clip shorter than the transition no longer gets a negative
  fade-out start (`st=-0.1`), and `transition_duration <= 0` drops the
  `fade`/`afade` filters instead of emitting `d=0.0` fades (#3259).
- Migration: `agentos migrate openclaw` now maps `google/gemini-*` models to
  the `gemini` provider and `zhipu/*` models to `zhipu`, and strips the
  prefix, instead of falling back to OpenRouter and ignoring the user's
  Gemini or Zhipu API key. `google/gemma-*` and other `google/` ids still go
  to OpenRouter (#3314).
- Memory: the curated store refuses an entry that the next read would split.
  An entry holding a line that is just `§` (the entry delimiter) was
  reported as one entry but read back as two, and one ending in `\n§` broke
  its neighbour instead; either way `remove` could no longer match it by the
  text that created it. `add`, `replace` and the add/replace operations of a
  batch (the memory tool's `operations` array, `memory.curated.batch`) now
  refuse both shapes, and a refused batch writes nothing. A `§` inside a
  line, an indented `§` or a bare `§` entry still store unchanged (#3363).
- Memory: with `memory.mmr_enabled` on, MMR diversity could drop a relevant
  CJK memory. Its similarity built CJK bigrams across the text between two
  words, so "会议 notes and 计划 draft" produced "议计", which appears nowhere
  in it. Bigrams are now built within each unbroken CJK run, the correction
  memory search's query terms got in #3180 (#3371).
- xAI OAuth: a caller that waited on the refresh lock reused the proactive
  refresh window computed for the token it read before the lock, not the
  one it found under it. When a concurrent caller had just swapped in a
  short-lived token, the stale hour-long window called it expiring and
  refreshed again at once, spending a second single-use refresh token. The
  window is now recomputed from the re-read token (#3212).
- `gmgn-market` skill: the `market signal` `--chain` parameter row and the
  argument hint list `robinhood`, `arc` and `stable`, as the rest of the
  skill already did (#3207).
- `gmgn-cooking` skill: the `cooking create` `--chain` parameter table and
  the guided launch flow list Robinhood (`trench`, `pons`), which the
  supported-chains sections already declared (#3206).
- `voice-conversion-studio` skill: the workflow names `voice_convert`'s
  required `target_voice` parameter instead of a `voice` field the tool
  does not have (#3165).

## [2026.9.29.post1] - 2026-09-29

### Added
- Desktop: the App card in Settings → About gets a Latest row under
  Version, like the Engine card's. It shows the newest version once known
  ("Not checked yet" before the first check) and the download percent
  beside it, so the target version stays visible for the whole download
  instead of disappearing when the progress bar replaces the "is
  available" notice (#3527).

### Changed
- Desktop: in a sidebar multi-selection the open chat no longer takes a
  darker tint than the other selected rows; every selected row gets the
  same fill (the open chat keeps its filled dot). Session rows also sit 2px
  apart, so a run of selected rows reads as separate pills instead of one
  merged block.

## [2026.9.29] - 2026-09-29

### Added
- Trading: **DCA mandates** — `agentos trade dca create ETH --usd 10 --every
  1d --cap 300` sets up a recurring buy the engine runs by itself. The cap,
  the schedule, the optional `--runs` and `--max-price` guards are ledger
  rows (schema v7: `mandates`, `mandate_runs`, `orders.mandate_id`), not a
  prompt; each buy is an ordinary swap order under the usual guardrails
  (threshold, daily cap, vault signing) and no LLM turn is spent on it.
  From an agent a mandate parks as `awaiting_approval`; the operator
  approves it once (desktop card, Missions panel, or `agentos trade dca
  approve`). `dca list|show|approve|reject|pause|resume|stop|run|update`
  round it out. Each `--json` command publishes an
  `application/vnd.agentos.dca+json` card that the chat renders with a
  live countdown to the next buy, a spent-of-cap progress bar, average buy
  price vs now, a buys chart and, on the desktop, the controls (Approve &
  start, Pause, Buy now, Stop). Gateway methods `trading.dca.*` (create/
  get/list agent-callable, the rest operator-only). The desk's DCA presets
  now create mandates instead of cron jobs; existing cron-based DCA
  missions keep running unchanged. Contract: `docs/dca.md`.

### Changed
- Desktop: sessions multi-selected in the sidebar show an accent tint only,
  without the 1px accent outline on each row, which stacked into a column of
  boxed pills over a run of adjacent selected rows. The tint goes from 16% to
  22% (32% on the selected open chat) so it still reads apart from the open
  chat's grey without the outline; in the default light palette the old tint
  and that grey were near identical (#3512).

### Fixed
- CLI: `agentos replay`, chat's `/new`, `/save`, `/approvals`, `/model` and
  `/use`, `agentos chat --model`/`--session` startup notices, the background
  task-group status line, and `agentos projects delete`/`move` printed a
  user-supplied or gateway-controlled string (a session title, a
  saved-transcript path, an approval scope/target, a model id, a
  `--session`/`--model` value, a subagent's error message, recorded free-text
  turn fields) straight into a Rich `console.print` call -- a bracketed value
  like `[redacted]` was either swallowed or raised a markup error and crashed
  the command. Escaped every site with `markup_escape` (`replay`'s transcript
  now prints with `markup=False, emoji=False, soft_wrap=True` to keep its
  plain-string contract), matching the fix already applied to `projects
  create`/`show`/`update` and chat's `/rename` (#2820/#2823/#2920, fixed in
  #2822/#2824/#2923) (#3319)
- musebook skill: migrate bundled references, publisher URL, and BASE_URL from
  the expired `musebook.lol` domain to the live `musebook.me` domain, and
  refresh `references/muse.txt` from the live board spec (#3435).
- Chat (web UI and desktop): the copy button on an assistant reply keeps the
  reply's line breaks. It read the rendered bubble's `textContent`, which
  drops every `<br>` and paragraph break, so a multi-line reply pasted as one
  run-on line. The copied text now follows what is drawn: soft line breaks,
  blank lines between paragraphs, list markers, tab-separated table cells and
  verbatim code blocks, without the code block's language label or its own
  Copy button.
- Desktop: ⌘N at the trading desk went to the Chat tab's new-chat home
  instead of starting a fresh desk session. It now takes the same path as
  ⌘⇧O, `/new` and the pen button: missions filed to the current desk
  session are paused first, and the desk stays put if one refuses (#3519)
- Chat: approving a plan from the plan card turned plan mode off but left
  the Toolbar's plan toggle showing it on until the next reload or session
  switch. The toggle now re-reads the flag once the approval settles
  (#3520)
- Desktop: with the sidebar collapsed the toolbar showed two sidebar
  toggles, one by the traffic lights and one in the right-hand cluster
  before the notification bell, and with it open the only toggle sat on the
  right, away from the sidebar. There is now one toggle, always on the
  left; it reads "Hide sidebar" or "Show sidebar" to match what it will do,
  and its tooltip shows ⌘⇧S (#3522)
- Desktop: after ⌘N the new session's composer often had no focus, so
  typing went nowhere until you clicked into it. The chat view stays mounted
  across a new session and the composer only focused itself on mount; it is
  now focused on every new session, from ⌘N, ⌘⇧O, `/new`, the pen button or
  the sidebar's New session, in Chat mode and at the trading desk (#3524)

## [2026.9.28] - 2026-09-28

### Added
- Desktop: select several sessions in the sidebar and act on them at once.
  Cmd-click toggles a row, Shift-click selects the range from the last row
  clicked (in the order shown, chats in open project folders included),
  Cmd+A selects every row shown and Escape clears. Right-clicking inside the
  selection opens one menu for all of it: Pin, Mark as unread, Archive and
  **Delete N sessions…**, which asks once and sends a single
  `sessions.delete` with `keys`. Rows the gateway could not delete stay
  selected and a toast gives the count. A plain click still opens the chat
  and clears the selection. Deleting one session also reads the gateway's
  per-key `errors` now, instead of reporting a failed delete as done (#3485).
- Trading: `agentos trade lp pool|ranges|position|positions` read Uniswap V4
  liquidity on Base and Robinhood Chain — a token's deepest pool (reserves,
  TVL, market cap, launcher, whether the LP is locked), its liquidity
  distribution, one position NFT, or every position of the vault's wallets.
  Backed by the read-only gateway methods `trading.lp.*` (allowed for an
  agent), the engine's own RPCs and the V4 library of the bundled
  `senior-unilp-manager` skill. Each command also writes an
  `application/vnd.agentos.lp+json` card for the chat unless `--no-card`
  (payload: `docs/lp-cards.md`).
- Trading: `agentos trade lp collect|remove|add` change a vault wallet's
  Uniswap V4 positions — collect fees, remove liquidity (`--pct 100` burns
  the NFT), add liquidity (`--usd` or token amounts, `--range
  mcap:LO-HI|pct:N|full|ticks:LO:HI`, `--to-position` to top up) — through
  the order pipeline: every LP write is simulated, then **always** parks for
  approval (agent or not; an agent's add counts toward the daily cap), is
  re-checked against the approved bounds on approval (`trading.price_moved`),
  approves exactly what it may pull through Permit2 (never unlimited), sends
  `modifyLiquidities` and books `lp_collect` / `lp_remove` / `lp_add` ledger
  entries, including a mint's new tokenId. New gateway methods
  `trading.lp.collect|remove|add` (agent-callable; approval stays
  operator-only); with `--json` a confirmed order is followed by the
  refreshed position card. The phase-1 read methods now echo `request` so a
  card can refresh itself. Contract: `docs/lp-write.md`.
- Desktop: each project folder in the sidebar has a `+` just left of its chat
  count that starts a new chat in that project with its agent, as the
  folder's **New chat** menu item does. It shows on hover, on keyboard focus
  and while the folder's menu is open, and the count does not move when it
  appears (#3489).

### Changed
- Desktop: the mode pill reads Chat | Trade, and the strip no longer says
  LIVE while a reply streams. The tab is a verb like its sibling, and the
  streaming reply is visible in the chat itself; the word only repeated it.
  AWAITING and RUNNING stay: a pending decision and a mission in flight are
  things the chat does not show on its own.
- Desktop: the inline new-project row in the sidebar no longer draws a ring
  of its own around the whole row, so the focused name field shows one
  outline instead of two (#3484).

### Fixed
- Chat (desktop and Web UI): a message queued while a turn was running no
  longer follows you into the next session and gets sent there. The pending
  queue is now kept per session — switching sessions (or starting a new chat)
  leaves it with its own session, which sends it once that turn ends (on
  return, if the turn finished while you were elsewhere).
- `apply_patch` refused every patch a GPT model wrote. OpenAI models open
  hunks on a bare `@@` (or `@@ <a line to search past>`) with no line numbers,
  and the parser knew only the numbered `@@@ -a,b +c,d @@@` header, so each
  call failed with "expected a '@@@ ' hunk header" and the retry with a bare
  `@@@` failed the same way. Context-anchored hunks are now located by their
  context and removed lines (after the anchor, from where the previous hunk
  ended), along with a headerless first hunk, `*** End of File`, and a
  unified-diff `@@ -a,b +c,d @@` header. The located lines must still match
  the file exactly, and a miss in any file leaves every file untouched (#3490).
- Security: secret redaction and the payload guard matched connection strings
  against a scheme list that carried `redis` and `amqp` but not their TLS
  spellings, so `rediss://user:password@host` (what `REDIS_TLS_URL` holds) and
  `amqps://…` reached the model -- and passed the guard -- verbatim while the
  plain `redis://`/`amqp://` spellings were masked (#3373).
- `docx` skill: an `edit_docx` op carrying a JSON `null` -- the way a caller
  clears a placeholder or empties a run -- wrote the literal word "None" into
  the document instead. `null` now resolves to an empty string, while every
  other value keeps its `str()` so `0` and `false` still print as themselves
  (#3417).
- `memory_get`: the `from`/`lines` range now counts lines the way every other
  tool does and returns the file's own text. #3176 moved `grep_search` and
  `apply_patch` onto `split_lines` because `str.splitlines()` also breaks on a
  form feed, NEL and U+2028, which `read_file` does not; `memory_get` kept
  `str.splitlines()`, so it numbered lines no other tool numbers and the slice
  was rejoined with `"\n"` -- turning each of those characters into a newline.
  The same tool therefore returned different text for the same file depending
  on whether a range was passed. It now slices `split_lines_keepends` and joins
  on `""`, so a full-file range equals the file. A range also keeps the line
  terminators it has on disk, where the last line of a range previously lost
  its newline.

- Secret redaction: a connection string with an empty username no longer
  reaches the model with its password intact. `_DB_CONNSTR_RE` lists
  `postgres`, `mysql`, `mongodb`, `redis` and `amqp` deliberately, but required
  a non-empty username before the colon -- so `redis://user:pw@host` was masked
  while `redis://:pw@host` was not. That empty field is the canonical Redis URL
  (Redis had no usernames before ACLs, so it is what a `REDIS_URL` holds), and
  `postgres`, `amqp`, `mongodb` and `mysql` accept the same shape.
  `_URL_USERINFO_RE` had the identical `+` and the same consequence for
  `https://:token@host`. Both now accept an empty username. This is the default
  path for an agent reading a `.env` or `docker-compose.yml`:
  `AGENTOS_REDACT_SECRETS` is on by default and `redact_file_output` is the one
  policy behind `read_file`, `grep_search`, `read_spreadsheet` and `edit_file`.

- MS Teams channel: `_message_conversation_keys` mapped every outbound
  activity id to its conversation and never evicted, so a long-running bot
  grew one entry per message sent for the life of the process. It is now a
  bounded LRU registry (#3052).

- Approval queue: a process that shares a state directory with a live gateway
  but has no approval surface of its own can no longer queue approvals there.
  A test or probe script that imported the shell tool and drove
  `_check_exec_approval` wrote every gated command — including
  `bash -c "rm -rf /etc"` — as a pending row in `~/.agentos/state/
  approval_queue.sqlite`, and the running desktop app popped "Approval needed
  for exec" at a user who never issued it. `ApprovalQueue.request()` now
  checks `gateway.pid` and the OS lock on `gateway.pid.lock` (the same
  liveness test the gateway uses to refuse a second instance) and raises
  `ApprovalQueueOwnedByGatewayError` naming the owning pid and the
  `AGENTOS_STATE_DIR` fix. The CLI claims a local surface at startup, so
  `agentos chat --standalone` and `agentos agent` keep working beside a
  running gateway; a stale pid file from a crashed gateway does not block.

- `senior-unilp-manager`: a node that refuses the simulated `eth_call` — a
  rate limit, a transient internal error, an HTTP-level failure — no longer
  prints `result: REVERTED` with "Fix the parameters"; the dry-run reports
  `REFUSED (node fault — not a contract revert)` and says to retry. Only a
  contract that answered (code 3, a message naming a revert, or a non-empty
  hex revert blob) may be reported as a revert (#3355)

- `pptx` skill: `render_thumbs.sh --dpi` is now validated as a positive number
  before `soffice` runs. A negative or zero value used to reach `pdftoppm -r`
  unchecked and silently produce a 1x1 pixel "thumbnail" while the script
  reported success; a non-numeric value errored, but only after a full
  LibreOffice conversion, and under exit code 4 ("conversion failed") instead
  of the script's own "bad arguments" code, 1 (#3327)

- `title-card-image` skill: a Japanese kana headline (hiragana, katakana,
  half-width katakana) is wrapped by character count instead of being set as
  one unbroken line, and each explicit line of a multi-line headline is
  wrapped to `--max-chars-per-line` rather than passed through as is. Hangul
  still wraps on whitespace, and a word longer than the limit still keeps its
  own line (#2439).

- Zhipu/GLM provider: `glm-4.6` no longer silently loses reasoning support.
  `get_capabilities`'s zai reasoning-shape prefix check listed `glm-4.5` and
  `glm-4.7` but skipped `glm-4.6` — even though `engine/reasoning_hint.py`'s
  own reasoning-family markers already list `glm-4.6` right next to
  `glm-4.7` — so a request to `glm-4.6` got `supports_reasoning=False` and
  never carried the `thinking` payload key, silently dropping a configured
  `thinking_level` with no error anywhere (#2618).
- Sandbox: a delete wrapped in a quoted shell string — `bash -c "rm -rf /etc"`,
  `sh -c 'rm -rf ~/.ssh'` — is caught by the sensitive-path hard block. The
  intent extractor matched `rm` up to the wrapper's closing quote, `shlex`
  refused the unbalanced quote, and the whitespace fallback kept it glued to
  the target (`/etc"`), so no sensitive path matched. The delete tail is now
  retried with the stray quote trimmed (#2141).
- Gateway: `usage.status` and `usage.cost` count every stored session instead
  of the first 100 that `list_sessions` returns by default, so the Usage and
  Overview totals no longer undercount and a `sessionKey` lookup for an older
  session resolves. `usage.cost` also filters by the agent and channel stored
  on the session record, falling back to the scope encoded in its key, so a
  session keyed `agent:main:…` but stored under another agent or channel is
  no longer missed (#2232).
- `gmgn-holder-analysis` skill: a failing or rate-limited `created-tokens`
  lookup no longer aborts the whole holder analysis. It is a secondary
  enrichment call, so a non-zero `gmgn-cli` exit or an unexpected payload now
  costs only the creator's token-history section (#2429).
- Sessions: branching with `fork_transcript=True` keeps each copied row's
  `reasoning_content`, `tool_call_id` and input-provenance fields. The fork
  rebuilt rows from a hand-written column list that had drifted; it now copies
  the row itself and resets only its identity, so a column added later is
  carried over too (#2582).
- `srt-from-script` skill: a cue never ends past its own shot. The 800 ms
  readability floor was applied without checking the shot boundary, so a shot
  shorter than 800 ms emitted a cue that overlapped the next one; such a shot
  now gets a cue spanning the whole shot (#2588).
- `agentos migrate openclaw`: a multi-paragraph daily note stays whole under its
  `## Imported daily memory:` header instead of losing the header and landing
  under an unrelated heading when its first paragraph already existed in
  `MEMORY.md`. Re-running the migration after adding your own notes or a
  `memory add` entry still reports `skipped`, and a sibling workspace's
  `MEMORY.md` paragraphs are still deduped one by one (#3092).
- `apply_patch`: a hunk whose start line lies past the end of the file is
  rejected with `Hunk start line N exceeds file length (M lines)` and the file
  is left untouched. A hunk of only `+` lines never reached the bounds check,
  so it was appended at EOF and reported as applied. Appending right after the
  last line still works (#2632).
- `nano-banana-pro` skill: the sleep between retries no longer drops back to
  2 s when the schedule moves on to a fallback model. The backoff used the
  per-model attempt count, which restarts at 1 for each fallback; it now uses
  the overall attempt number, so the waits run 2 s, 4 s, 8 s instead of 2 s,
  4 s, 2 s (#2637).
- Memory: the curated store's `add` refuses a `MEMORY.md`/`USER.md` that an
  external writer has left out of the store's own format, as `replace`,
  `remove` and batch already did, instead of rewriting it with no sign the
  drift existed. `add`'s rewrite never lost data (the parser keeps every
  non-empty segment), so what this adds is the signal; the cost is that a
  whitespace-only hand edit, such as a blank line before a `§`, now blocks
  every memory write until the file is fixed by hand. A refused retry against
  an unchanged file reuses the existing `.bak` snapshot, and the error no
  longer tells the model to recover the entries via `add` (#2952).
- `pdf-toolkit` skill: `split.py` clamps a `--pages` range to the document
  before expanding it, so `1-100000000` on a five-page PDF no longer exhausts
  memory. `skipped_pages` lists at most 1000 pages and counts the rest under
  `skipped_pages_omitted`, and the open-ended ranges `N-` (to the last page)
  and `-M` (from page 1) are accepted (#2996).
- Safety: `wrap_untrusted_boundary()` now entity-escapes a close marker that
  carries attributes or a slash (`</untrusted foo>`, `</untrusted\tbar=1>`,
  `</untrusted/>`), so fetched content can no longer appear to close the
  untrusted envelope early. The pattern stays bounded on hostile input: a
  1 MiB body of unterminated `</untrusted ` markers is scanned in tens of
  milliseconds (#3017).
- Gateway: the in-memory usage query applies `tool_name`, `start_date` and
  `end_date`. A gateway's tracker has no database, so `usage.cost` with a tool
  filter used to return every turn row; a tool filter now returns nothing,
  and dates are read as the SQLite path reads them (#3034).
- `git_diff` tool: before the first commit, the default staged + unstaged view
  diffs against the empty tree (the SHA-1 or SHA-256 id, from the repository's
  object format) instead of bare `--cached`, so edits made after staging are
  no longer dropped (#3072).
- Sandbox: `gh`'s Windows config directory (`%APPDATA%\GitHub CLI`, where
  `hosts.yml` holds the token) is now on the sensitive-path denylist, and the
  `~/AppData/Roaming` entries also follow a redirected `%APPDATA%`. A
  `hosts.yml` anywhere else, such as an Ansible inventory, is masked when read
  but not blocked (#3078).

## [2026.9.26] - 2026-09-26

### Changed
- Desktop: a generated file shows as a file card in the chat instead of a
  bare link that spelled out its mime type: a tile tinted and drawn by kind
  (spreadsheet, document, PDF, presentation, archive, data, code, web page),
  the file name, a plain subtitle such as "Spreadsheet · XLSX · 5 KB", and a
  Download button. The shared transcript now stamps the kind, that subtitle
  and the action label on the chip (`data-artifact-kind`, `-summary`,
  `-action`) so a host can draw it as a card; the web console's chip is
  unchanged.

### Fixed
- Desktop: a file the agent generated (an `.xlsx` from `create_xlsx`, a PDF,
  a CSV) can be downloaded from its chip in the chat. Two things were wrong.
  The shared transcript built every artifact URL relative to the page, which
  is right for the console the gateway serves and wrong for the desktop
  renderer, which loads from disk: the chip's link resolved to the dev server
  (saving an HTML page under the Excel file's name) or to `file://` (saving
  nothing), and the same relative URLs broke image previews, audio and chart
  artifacts in the desktop. Off gateway the URLs now keep the gateway origin,
  and a click on the chip goes through the authenticated fetch instead of a
  cross-origin `download` link the shell refuses to navigate to; the file
  then goes out through the normal save dialog, and a download the gateway
  does not answer shows a toast rather than nothing. Second, that fetch — and
  every other `fetch` the desktop makes to the gateway: bootstrap, the
  approvals poll, file uploads — failed as a CORS error: the app presents the
  gateway's own origin on loopback requests (the gateway refuses `file://`),
  the gateway reflects it in `Access-Control-Allow-Origin`, and Chromium
  compared that with the renderer's real origin. The main process now
  translates the answer back to the renderer's origin.

## [2026.9.25] - 2026-09-25

### Fixed
- Trading: a request to bridge funds between chains is answered in one
  message as not supported, and nothing runs for it. AgentOS has no bridge,
  but neither the desk's agent nor the `wallet-trading` skill said so. Asked
  to "chuyển 0.001 ETH qua Robinhood chain", the desk read a send and asked
  for a recipient address; asked to bridge from an ordinary chat, the agent
  spent seven minutes on `--help` pages and web searches, then posted the
  wallet's address to a bridge's quote API and recommended third-party
  bridges. The desk's agent files move to v9, so the desktop rewrites them
  once.

## [2026.9.24.post1] - 2026-09-24

### Fixed
- The background memory review (the turn that runs every N user turns to
  curate MEMORY.md) can no longer put an approval prompt in front of the
  user. It ran with the full tool surface, so a model that "saved" through
  `apply_patch` instead of the memory tool tripped the out-of-workspace gate
  and the user was asked to approve a hash for a write they never requested.
  The review now sees only the memory tools and runs unattended.

- `apply_patch` approvals name the files being written, not just the
  workspace: the prompt showed a patch fingerprint and the workspace path,
  which was no basis for a decision. The gateway also logs
  `build_services.workspace_in_temp_dir` when the configured workspace lives
  under the OS temp directory, since that turns every ordinary write into an
  out-of-workspace approval.

- Desktop: the approval prompt rendered as bare text and unstyled buttons
  over the chat. It reused the console's prompt, whose panel styling only
  exists under the console's stylesheet. The desktop now has its own
  alert-shaped dialog that lists the target files, drops the patch
  fingerprint, and defaults to Deny.

- `execute_code`: a delete behind a prefix command no longer skips the approval
  prompt. `_check_code_destructive` gates the approval flow -- when it returns
  nothing the tool runs the code without asking -- and `_PREFIX_CMD_PATTERN`
  missed two cases. It matched only the bare spelling, so `env rm -rf /data` was
  caught but `/usr/bin/env rm -rf /data` was not, although the shell branch
  beside it already allows a path (`/bin/bash -c ...` was handled). And `exec`,
  `command`, `builtin`, `setsid`, `stdbuf`, `ionice`, `chroot` and `busybox`
  were not modelled at all. All are now recognised, with a test that a long run
  of prefixes with no delete behind it still cannot backtrack.

- Memory provider fencing: recalled text can no longer smuggle a
  `<memory-context>` tag past `sanitize_context`. The function made a single
  pass of each regex, and deleting a match rejoins what sat on either side of
  it -- so `<<memory-context>memory-context>` contains exactly one tag, and
  removing that tag spells a live one from the two halves left behind. The same
  trick spells a closing tag, which ended the fenced block early and left the
  rest of the recalled text outside it, where the model reads it as ordinary
  context instead of as recalled reference data. The strip now repeats until
  the text stops changing, capped at 16 passes with an angle-bracket fallback
  so a deeply nested payload cannot make it rescan the string indefinitely. Of
  200,000 randomised payloads, 341 came back carrying a live tag before this
  change and none do now.

- `xlsx` skill: `edit_xlsx.py`'s `merge_cells` op and `create_xlsx.py`'s
  `merged` spec passed a range straight to openpyxl, which accepts one that
  intersects an existing merge and writes intersecting `mergeCell` entries --
  a file Excel reports as corrupt and repairs on open -- while the run reported
  `{"applied": 1}`. A malformed range already failed loudly with nothing
  written; an overlapping one now fails the same way, before `wb.save`, with a
  `ValueError` naming the sheet and both ranges. An *identical* range stays the
  no-op it has always been -- it produces the same workbook -- and the
  malformed path is unchanged (#3280).
- Scheduler: a cron job's next fire time is found by jumping a field at a time
  instead of testing every minute for up to four years. A yearly schedule
  cost ~1 s (1.4 s with a timezone), a leap-day one ~4 s and an impossible
  date ~4 s before failing — on the gateway's event loop at every add, after
  every run and for every job at boot. Results are unchanged, including the
  daylight-saving edges (#3099)
- Slack: `send_streaming` had no message-length rollover. `send()` splits a
  long reply at `_SLACK_MESSAGE_TEXT_LIMIT`, but a streamed reply passed the
  whole accumulated text to every `chat.update`, so past Slack's 40000-character
  cap the update was rejected with `msg_too_long` and the reply failed part
  way through. The open message is now edited up to the largest prefix that
  fits, frozen there, and the rest opens a new message in the same thread --
  the rollover Telegram, Discord and Teams already do. The final flush is also
  skipped when nothing arrived after the last edit, as in those adapters, so a
  short stream no longer ends with a `chat.update` that repeats the previous
  one verbatim. A rollover inside a fenced code block keeps the block's text
  intact: the splitter closes the fence on one message and reopens it on the
  next, so the watermark advances by the source characters consumed rather
  than by the closed head's length, and the reopener travels with the message
  that continues the block (#3068).
- `apply_patch`: the reason a patch was refused now reaches the model — the
  missing marker, the offending line, the bad hunk header, the path outside the
  workspace, the mismatched context — instead of "The tool received an invalid
  argument". A context mismatch, which quotes a line of the target file, is
  masked the way `read_file` output is (#2977)
- `musebook` skill: `keygen --save` refuses to run when the identity file
  already holds a secret, since replacing it in place would lose that muse
  for good with no recovery. `--force` now offers a supported way to
  intentionally replace the stored secret, named alongside `MUSE_STATE_DIR`
  in the refusal message; it still refuses on an identity file that exists
  but cannot be read as JSON. (#2668)

## [2026.9.24] - 2026-09-24

### Added

- Desktop: the Settings → Pilot Router pane offers the experimental `jev`
  router strategy beside Pilot and LLM judge. Picking it reveals a TypeSafe
  API key field and a high-risk floor slider; the key is checked against
  typesafe.ai on save and a bad key is refused with the server's message.
  Leaving the key blank keeps the stored key or `TYPESAFE_API_KEY`.

### Changed

- Desktop: the release workflow (`desktop-release.yml`) can be run by hand
  for any tag, builds from an explicit git ref, and publishes to a chosen
  repository (default `use-agent-os/agent-os`) through the
  `DESKTOP_RELEASE_TOKEN` secret when that is not the repository it runs in.
  The bundled `app-update.yml` follows the publish target, and a build is
  only published after `codesign --verify`, `stapler validate` and `spctl
  --assess` pass and `latest-mac.yml` lists both architectures.

- Desktop: one notice per release, for the engine and the app together.
  The app checks both on its own (after launch, when the window regains
  focus, and every 5 minutes) and announces a hit with a single toast and a
  standing pill in the toolbar: "Update" installs the engine and downloads
  the app, "Restart" relaunches on the downloaded build, and "Restart
  gateway" appears when a terminal upgraded the engine under a running
  gateway. Nothing downloads or installs without that click, and an Update
  that would cut a live session opens Settings → About to ask first;
  quitting the app no longer installs a downloaded build behind your back.
  The restart is refused, with the reason shown, while the engine updater or
  the first-run installer is still running. A download or restart that fails
  stays visible as "Update failed" with Try again. Silent checks never show
  an error banner.

- The AgentOS Aggregator moved to `https://agg.useagentos.dev`. The old host,
  `agg.404defi.capital`, no longer resolves, so the default
  `trading.aggregator_base_url` now points at the new domain. An install that
  pinned the old URL in `config.toml` must set the new one:
  `agentos config set trading.aggregator_base_url https://agg.useagentos.dev`.

- Router: the recommended tier profiles for Surplus, OpenCAP, OpenRouter and
  Bankr move `c1`, `c2` and `c3` up a generation. `c1` is now `gpt-6-luna`
  (`openai/gpt-6-luna` on OpenRouter), `c2` is `glm-5.3` (`z-ai/glm-5.3`), and
  `c3` is `claude-opus-5.5` (`anthropic/claude-opus-5.5`). `c0` and
  `image_model` are unchanged. The default `llm.model` and the `agentos init`
  wizard default follow `c1`, and the legacy Opus 4.7/4.8 and GLM 5.1
  migrations now land on the new ids. The new ids are registered with the
  prices and windows their live catalogs publish. On the three gateway
  profiles `gpt-6-luna` (0.10/0.50 per 1M) costs less than the `c0`
  `deepseek-v4.1-flash` (0.15/0.60), so with `cost_aware` on (the default)
  turns routed to `c0` there run on `c1` instead. Configs that pin tiers
  explicitly are not rewritten.

### Fixed

- CI: the Control UI build failed on `qrcode-generator`, whose npm tarball
  carries no license file. Its MIT text is vendored at
  `frontend/vendor-licenses/qrcode-generator-LICENSE.txt` and appended to the
  generated third-party ledger like `fancy-canvas` already was.

- Release tooling: the version bump script now lives in the repository as
  `scripts/pump_version.py` (it used to be a local-only skill file), and the
  root `.gitignore` no longer swallows the desktop app icon and provider
  logos.

- Desktop: a `.postN` release could never be offered as an update.
  electron-builder rewrote `2026.9.22.post1` to `2026.9.2-2.post1`, which
  semver sorts before 2026.9.2, so electron-updater saw every `.post` build
  as older. The packaged app is now versioned by a semver twin of the CalVer
  (`2026.9.22.post1` → `2026.922.1`, month and day folded into the minor,
  post number as the patch) while About, the menu, the engine installer and
  the updater's own display keep showing the CalVer.

- pptx `render_thumbs.sh` aborted with `range_args[@]: unbound variable` on
  the macOS system bash (3.2) whenever `--range` was not given: an empty
  array is unbound under `set -u` there. The expansion is now guarded, so the
  script renders every slide again on a stock macOS install.

- Pricing: `deepseek/deepseek-v4-flash`, the OpenRouter `c0` default, is now
  pinned to DeepSeek's 0.14/0.28 rate like `deepseek/deepseek-v4-pro`.
  OpenRouter often lists no DeepSeek-owned endpoint for it, so the live
  lookup took whichever reseller came first, and that price moved between
  fetches (0.54 on one, 1.10 on the next). Above `c1`'s 0.60 the cost-aware
  router sent every `c0` turn to `openai/gpt-6-luna`, which also failed
  the pilot golden-set test on main CI. The test suite now keeps
  OpenRouter and Surplus price lookups offline by default, as it already did
  for OpenCAP.

- Pricing: the live OpenRouter price for a model now comes from the owner's
  standard endpoint rather than whichever of its service tiers is listed
  first. OpenRouter lists `openai/gpt-6-luna`'s `openai/flex` tier (0.05/0.25)
  ahead of `openai` (0.10/0.50), and taking it made the cost-aware router
  treat `c1` as cheaper than `c0` on the OpenRouter profile.

- Provider: a genuinely failed tool result could reach the model as a bare
  digest with no failure information. `_final_hard_cap_payload_once` asked
  `_tool_content_is_critical` about content that up to three earlier
  compaction tiers had already truncated, and those tiers slice on raw
  character position with no idea where `execution_status` sits. Whether the
  diagnostics survived depended only on where the marker happened to be in the
  JSON: a marker in the middle was lost at the *first* tier, a trailing one at
  the emergency tier, and only a leading one reached the hard cap. Criticality
  is now decided once, on the original content, before any tier runs, and that
  verdict is carried into every tier that rewrites tool content. Preserved
  results keep each diagnostic field bounded rather than verbatim, every
  other field -- nested or not -- is bounded by the tier's own compactor
  rather than collapsed to a digest, and if the preserved form no longer
  fits the budget the whole chain is rebuilt without
  preservation, so this can never turn a request that previously succeeded
  into `ProviderRequestBudgetExceededError` (#2363).

- `http_request`: with `output_path` set, `body_preview` is now cut at
  `_TEXT_BODY_LIMIT` *characters*, the way the inline `body` on the other
  branch already is. It was cut out of the raw bytes, so a page in any script
  that is not Latin-1 previewed about a third as much text as an ASCII one at
  the same cap, and the character straddling the cut reached the model as a
  `\ufffd` that was never in the document.

- Ollama provider: an image the user attached now reaches the model.
  `_build_ollama_message` had no branch for image blocks, so the block was
  skipped and the message went out as its text alone — the model answered
  about a picture it was never sent, and nothing reported the loss. Images are
  now carried in Ollama's per-message `images` field as bare base64.

- `skill_edit` erased existing YAML frontmatter metadata (`requires`,
  `install`, `metadata.agentos`, and custom keys) when updating a skill's
  description or content ([#2426](https://github.com/use-agent-os/agent-os/issues/2426)).
  Existing frontmatter and unmodified sections are now preserved.

- `skills/pptx`: preserve empty table cell positions in `extract_text` to prevent column misalignment.

- Skills: the non-UTF-8 stdio sweep is finished. 39 bundled scripts still
  wrote through the console code page and died with `UnicodeEncodeError` on
  a cp1252/cp936 console or under `PYTHONIOENCODING=ascii` -- often after
  the real work had succeeded; the four pipe receivers (`kline_chart` x2,
  `chain_cards`, `rwa_cards`) decoded their piped payload through it too, and
  the three gmgn scripts read `gmgn-cli` output through the locale via
  `subprocess.run(text=True)`. The `_write_stdout` helper earlier batches had
  copied into nine files now lives once in `agentos.skill_stdio`, beside a
  `configure_utf8_stdio()` for scripts that print progressively and a
  `SUBPROCESS_UTF8` for child output; every script imports it, and
  `tests/test_skill_stdout_utf8.py` is parametrised over the bundled tree so
  a script added without the convention fails on its own (#2804; supersedes
  #2783, #2781, #2771, #2713, #2692, #2648, #2643, #2634).

- Security: the sandbox denylist and the terminal-redaction gate kept
  separate lists of credential directories and had drifted -- `~/.azure`,
  `~/.config/gh`, `~/.anthropic` and `~/.openai` were blocked for
  `read_file` but `cat` of the same files skipped the assignment pass, so
  `~/.azure/service_principal_entries.json` handed the model its
  `client_secret`. One list (`CREDENTIAL_HOME_DIRS`) now feeds both layers.
  Seven credential files (`.my.cnf`, `.boto`, `.s3cfg`, `.yarnrc.yml`,
  `gradle.properties`, `credentials.toml`, `credentials.tfrc.json`) and
  `service-account*.json` are now masked when read, without being
  hard-blocked, since they sit among build configuration an agent needs. An unquoted Windows-native path
  (`type C:\dir\.aws\credentials`) was invisible to the gate because
  `shlex` ate the backslashes; it is now read literally as well
  (#2621).

- `apply_patch`: an `*** Update File:` block with no `@@@ ` hunks — a
  unified-diff `@@ -1,1 +1,1 @@` header, a note, or nothing at all — is refused
  with the offending line named, instead of rewriting the file unchanged and
  reporting `1 file(s) modified` (#2837)

- `code_exec` destructive check: a delete wrapped in a Unix shell
  (`bash -c 'rm -rf /x'`, `sh -c`, `zsh`/`dash`/`ksh`/`fish`/`csh`, path-prefixed
  or with `-o pipefail`) or behind a value-taking PowerShell flag
  (`powershell -ExecutionPolicy Bypass -c Remove-Item …`, `-ep`, `-wd`) is now
  flagged in both the argv and the string form. Flag values are matched per flag,
  so `bash -c 'git rm --cached x'` and `pwsh -File build.ps1 rm` stay allowed, and
  a long run of `sudo -x` flags no longer backtracks exponentially (#2096).

- Security: `.pgpass` and `.netrc` are named credential files, the gate
  fired for `cat ~/.pgpass`, and the password still reached the model --
  the assignment pass only understands `name=value`, and neither format
  has one (`.pgpass` is positional `host:port:db:user:password`; `.netrc`
  is `machine H login U password P`). Each now gets a format rule keyed on
  the file's basename, on both the terminal and the file-read surface,
  masking the password whole rather than with the head/tail reveal meant
  for identifying vendor keys (#2620).

- Security: `is_env_dump_command` judged a shell segment by its first token
  alone, so `sudo printenv` and `/usr/bin/env` were not dumps -- the
  environment reached the model with only shape matching, and an opaque
  `DATABASE_PASSWORD` went straight through -- while `set -e`,
  `export X=y && ...` and `env python3 build.py` *were* dumps, so the output
  of whatever followed got the assignment pass and `secret_key =
  self._secret_key` in a `cat` of source came back masked. The command is
  now found under any wrapper that runs it and by its basename, and its
  arguments decide what it does; redirections such as `env 2>&1` are not
  operands, and `env -i printenv` is judged as the `printenv` it runs (#2617).

- Tools: `exec_command` leaked its process tree. On Windows a timeout called
  `proc.kill()` -- `TerminateProcess` on the `cmd.exe` asyncio tracks -- and
  whatever `cmd.exe` had spawned ran on orphaned for the life of the gateway;
  the timeout now goes through `taskkill /T /F`, the same fix `agentos
  upgrade` got in #541. On every platform an outer cancellation (a turn
  deadline, a session kill, a cancelled tool call) raised `CancelledError`,
  a `BaseException` the `except Exception` around the exec block never saw,
  so nothing was cleaned up at all; the cancellation path now runs the same
  tree kill, shielded so a second cancellation cannot interrupt it, and then
  propagates (#2507).

- Scheduler: a cron job with a `tz` mis-fired across daylight-saving
  transitions. `_next_run` walked UTC minute by minute and matched the cron
  fields against the converted wall time — but a wall-clock time is not unique.
  On the fall-back night the hour repeats, so two UTC minutes both rendered as
  the scheduled local time and a *daily* job fired twice; on spring-forward the
  hour is skipped, so nothing rendered as the scheduled time and the job was
  silently skipped for that day. A fixed-hour schedule now fires on the first
  occurrence of an ambiguous local time only, while an interval schedule with a
  wildcard hour (`*/15 * * * *`, `0 * * * *`) keeps running through the
  repeated hour as standard cron does; a local time that does not exist fires
  once at the first instant after the gap. UTC-scheduled jobs are unchanged
  (#2472).

- Migration: `agentos migrate openclaw` writes the provider's own model id into
  `llm.model`. An OpenClaw reference such as `anthropic/claude-sonnet-4-5` was
  stored verbatim next to `llm.provider = "anthropic"`, so the Anthropic API was
  asked for a model with that literal name; only the `openrouter/` and `zai/`
  prefixes were being stripped. The `anthropic/`, `openai/`, `deepseek/` and
  `minimax/` prefixes, the ones `_provider_from_model` already reads the
  provider from, are now stripped the same way. The migration report's
  `skipped_model` shows the native id too.

- `session_search`: a short query in a non-Latin script now matches whichever
  case the user typed. #2897 answers terms below the three-character trigram
  floor (`go`, `db`, a two-character CJK word) with a `LIKE` scan "instead of
  by nothing", but SQLite's `LIKE` folds case for ASCII only -- so `db` found
  `DB` while `бд` did not find `БД` and `är` did not find `ÄRGER`, and the tool
  reported "No matches found." for a transcript it holds. Each short term is
  expanded to its per-character case forms before escaping; the expansion is
  bounded at four patterns and collapses to one for a caseless script such as
  CJK. The indexed path is unchanged -- `trigram` already folds the full
  Unicode range.

- Migration: `agentos migrate openclaw` and `agentos migrate hermes` no longer
  turn every remote MCP server into an SSE server with no headers. A server
  with a `url` was always written as `transport = "sse"` and its `headers`
  were dropped, so a hosted streamable-HTTP server that authenticates with an
  `Authorization` header arrived unable to connect, while OpenClaw's report
  called `headers`/`transport` "unsupported" although `MCPServerEntry` has both.
  An explicit `transport` (`streamable-http`, `streamable_http`, `http`, `sse`)
  is now kept, `headers` are carried over, and a URL server that names no
  transport stays on `sse` as before. Like the server's `env`, `headers` are
  migrated without `--migrate-secrets`.

- Migration: `agentos migrate openclaw` and `agentos migrate hermes` no longer
  copy a trailing inline comment into a migrated `.env` value. Both source
  runtimes read `.env` with a dotenv loader, so `OPENAI_API_KEY=sk-1 # work`
  is `sk-1` there, but the migrators only trimmed quote characters off the two
  ends and wrote `sk-1 # work` (or `sk-1'  # work` for a quoted value) into the
  new `.env`, where AgentOS reads it literally and the provider answers 401.
  A quoted value now ends at its closing quote and an unquoted one at the
  first whitespace followed by `#`; values without a comment are unchanged.

- `robinhood-chain-stocks` skill: a fetch of the Chainlink reference-data
  directory that failed at the network level (DNS, timeout, 5xx, a non-JSON
  body) aborted the entire run with `{"query": ..., "error": ...}`, discarding
  the on-chain reading the RPC had already answered (address, symbol, supply,
  the `uiMultiplier()` Stock-Token check, holder balance). The note the script
  keeps for this case -- "could not fetch the Chainlink feed directory; price
  unavailable, not disproven" -- was reachable only when the fetch *succeeded*
  with a non-list body. The directory is an optional price source: a fetch
  fault now degrades to that note with the cause recorded in
  `readErrors.feedDirectory`, so one unreachable host costs the price read
  instead of the whole dossier (#3290).

- Web UI: `control_ui.show_thinking = false` now stops the live reasoning
  stream. `chat.history` and `chat.thinking` honoured it, but every turn runs
  through `TaskRuntime`, whose event path forwarded each `session.event.thinking`
  and the `reasoning_content` on `session.event.done` to subscribed WebSockets
  regardless; the only check lived in the no-runtime fallback of
  `sessions.send`. With the flag off the gateway now drops thinking events and
  strips `reasoning_content` from `done`, as docs/web-ui.md describes (#3276).

- `agentos config set --config` (and `agents add`, onboarding and the
  hermes/openclaw migrations, which share `onboarding.config_store.load_config`)
  no longer copies a gateway auth token/password or the LLM API key that was
  supplied only through `AGENTOS_AUTH_TOKEN` / `AGENTOS_AUTH_PASSWORD` /
  `AGENTOS_LLM_API_KEY` into `config.toml`. Because the file beats the
  environment, the copy made a later rotation of the environment value a silent
  no-op. Setting `auth.token` or `llm.api_key` explicitly still writes it. If an
  earlier run already wrote such a value, it stays in the file until you remove
  it (#3269).

- Channel message splitting: a long fenced code block no longer arrives with a
  statement broken in two across the seam. `split_text_for_limit` documents
  that its cut is "nudged back to the nearest line/word boundary so a chunk
  doesn't end mid-word", but `_rebalance_open_fence` -- the branch taken for
  every chunk after the first of a long block -- used its binary-search cut
  raw, so `line_17 = compute(17)` was delivered as `line_17 ` and
  `= compute(17)` on separate lines of two separate Discord/Telegram messages.
  The cut is now nudged the same way, and the head no longer gains a blank line
  before the synthesized closing fence. The non-advancing-split guard from
  #2127 is preserved: the nudge only moves the cut forward of the fence, must
  keep at least half the span the search found, and falls back to the raw cut
  rather than failing.

- Memory search: MMR diversity re-ranking no longer collapses results written
  in a non-Latin, non-CJK script. `_jaccard_similarity` tokenized snippets with
  `[a-zA-Z0-9]+` plus a CJK pass, so a Cyrillic, Greek, Hangul, Arabic, Hebrew,
  Devanagari or Thai snippet yielded no tokens at all and any two of them
  scored a perfect 1.0 -- the penalty reserved for an exact duplicate, which
  pushed genuinely different results out of the top-k with nothing logged. The
  word class is now `[^\W_]+`, the same widening
  `memory_tools._memory_search_query_terms` already applies. ASCII and CJK
  tokenize exactly as before.

- Approvals: a destructive command approved with **once** no longer answers the
  same command in the session's later turns. `IntentApprovalCache` documents
  `once` as ending at the session's next user message, but the only
  `clear_scope("once", ...)` call was in the no-runtime fallback of
  `sessions.send`; the gateway always runs turns through `TaskRuntime`, so the
  grant lived for its full 30-minute TTL and the shell gate skipped the prompt
  (and elevated the call). A web, channel or CLI user message now ends the
  session's `once` grants when its turn starts. `always` grants, other
  sessions' grants and cron / subagent turns are untouched (#3274).

- Skills (video-still-animator): `resolve_ffmpeg` had drifted from the copies
  in video-merger and subtitle-burner -- it did not probe `C:\ffmpeg\bin` and
  returned early (skipping every fixed location) whenever `LOCALAPPDATA` was
  unset -- so an ffmpeg the other two skills found, this one reported as
  `not found`. The three resolvers now probe the same locations in the same
  order, and a test runs all three under one environment to keep it that way
  (#2435).

- `SubagentRegistry` retained completed, errored, and aborted subagent runs and
  their result text in `_runs` for the life of the agent because `archive()` was
  never called on task completion, leaving the bounded `_archived` cache empty;
  `SubagentManager.spawn` now moves finished subagents to `_archived` on completion
  and registry queries search both active and archived runs
  ([#2424](https://github.com/use-agent-os/agent-os/issues/2424)).

- `create_xlsx` bypassed zip timestamp and `docProps/core.xml` normalization,
  causing identical workbooks across turns to produce non-deterministic
  hashes that silently broke artifact session deduplication.

- Tools: `grep_search` and `apply_patch` counted lines with `str.splitlines()`,
  which breaks on eleven characters rather than the newline alone. A file
  carrying a lone carriage return or a form feed was numbered differently by
  different tools: `grep_search` reported a hit at a line `read_file`
  disagreed with, and `apply_patch` shifted every later line against the hunk
  headers, rejecting a correct patch as a context mismatch. Both now split on
  newlines only, and `grep_search` reads with `newline=""` so the default
  translation of a lone carriage return cannot renumber a file either
  (#3176).

- `subtitle-burner` skill: a subtitle path containing an apostrophe failed the
  burn outright (`No option name near ''s_cues.srt`). A `-vf` argument is
  tokenised twice -- by the filtergraph parser, then by the option parser --
  and the quote was escaped for only the first, so the second met a bare quote
  and swallowed the rest of the argument, taking `:force_style=...` into the
  filename on an odd quote count. The quote is now escaped at both levels
  (#3162).

- Observability: the log retention sweeper's family list named `agentos.log*`, a
  filename nothing in AgentOS writes, and matched no pattern against the gateway
  daemon's own `~/.agentos/logs/gateway.log` -- opened append-only by
  `agentos gateway start` and rotated by nothing. The one unbounded log was
  therefore never aged out, never counted against
  `observability.log_retention_max_total_mb`, and never tripped the sweep's
  `capped` flag. The stale pattern is replaced with `gateway.log*`, and that
  family is reclaimed by truncating in place rather than `unlink`, so the
  running daemon's inherited descriptor is not left appending into an orphaned
  inode (#3116).

- `xlsx` `edit_xlsx.py`: a `rename_sheet` lands on exactly the name asked for,
  or does nothing. openpyxl routes an assigned title through
  `avoid_duplicate_name`, so renaming onto a name another sheet held wrote
  `Summary1` and counted it as applied, and every later op addressing `Summary`
  then read and wrote the other sheet. A taken name is now refused and
  uncounted; a capitalisation-only rename is applied exactly (#2258).

- `deep-research` skill: the compiled report dropped every source's `relevance`
  and never named the source count, two of the five output elements SKILL.md
  enumerates. Relevance is the entire output of the five-axis rubric in
  `references/sources.md`, whose bar calls anything below 0.40 a dead end and
  which tells the host to record a paywalled page with `relevance: 0` -- so a
  dead end was cited in the same shape, with the same weight, as a primary
  source. `compile.py` now prints `[relevance N.NN]` on every reference line and
  the recorded source count in the Methodology block (#3115).

- `deep-research` skill: a sub-question's coverage counted the same URL once per
  time it was recorded, so re-submitting a source across rounds -- the normal
  shape of the documented loop, since `--print-fetches` reports how many sources
  are missing but never which URLs are already in hand -- reported the
  sub-question as fully covered, dropped it from the fetch list and from the
  report's "What this report does not cover" section, and cited the one source
  once per copy. `iterate.py --record` now counts one source per URL per
  sub-question and reports a `duplicates` count alongside `added` (#3114).

- CLI: `sessions list --since` read any digit-only value as epoch seconds
  with no plausibility check, so a date typed without separators
  (`20260101`) or a bare year (`2026`) landed in 1970 and the filter
  silently matched every session -- a full table, exit 0, no warning.
  Digit-only input is now read by its length: 8 digits is a compact
  `YYYYMMDD` date, 10 is epoch seconds, 13 is epoch milliseconds; anything
  else is rejected with `--since must be an ISO date/datetime, a compact
  date (YYYYMMDD), or an epoch timestamp in seconds (10 digits) or
  milliseconds (13 digits)`. An out-of-range value (e.g. a 14-digit
  string) previously reached `datetime.fromtimestamp`, whose range check
  is platform-dependent -- it raised on Windows but not on Linux, where it
  silently produced a valid-looking date thousands of years out -- so
  epoch-timestamp conversion now goes through plain `timedelta` arithmetic
  instead, which raises the same way on every platform (#2132).

- CLI: `agentos config set KEY VALUE` now validates the value before printing
  the `export AGENTOS_GATEWAY_…` line, the way it already did with `--config`;
  `agentos gateway run` / `start` report an invalid setting as one line per
  error, naming the environment variable that supplies it, instead of a
  pydantic traceback (#3100)
- Router task-type detection: a code-port request naming Go, C, Objective-C,
  F#, Visual Basic, VBA or Node.js is no longer read as a translation and
  capped to the cheapest tier. The guard already covered `golang`, `c++`,
  `c#` and `.net`, so each of these families was in scope but one of its
  members was missing — the same defect #1198 fixed for `c++`/`c#`/`.NET`.
  `go`, `c` and `r` are matched only in target position, since they are
  ordinary English words as well as language names. (#2968)

- CLI: a copy-pasteable hint whose path holds `$` or a backtick is now escaped
  for PowerShell inside its double quotes; `"C:\home\Jo$hn\config.toml"`
  pasted into PowerShell used to expand `$hn` and open the wrong path (#2978)

- Telegram: a Markdown table header or row label written as `*italic*` (or
  `***bold italic***`) no longer leaks its asterisks into the rendered
  `<b>…</b>`; the label path strips single-asterisk italics the way it already
  stripped `_italic_` (#2964)
- Channels (Telegram): a backslash-escaped Markdown character was printed to
  the reader *and* the formatting it was meant to suppress was applied anyway.
  `_render_inline` ran its emphasis passes as plain regex substitutions over
  the escaped text, with no notion of a preceding backslash, and
  `_replace_code_spans` treated a backslash-escaped backtick as a delimiter --
  so `\*not italic\*` reached the reader as `\<i>not italic\</i>` and a
  backslash-escaped backtick pair opened a real `<code>` span. The table
  label strip had the same defect with a different outcome: `\*x\*` in a
  header or row label came out as `\x\`. CommonMark consumes the backslash
  and makes the character literal: the code-span scan now skips an escaped
  backtick as an opener, and inline escapes are parked before the URL and
  emphasis passes and before the label strip, restored afterwards as the
  bare character (HTML-escaped on the way out).

- Skills (`poolsdotfun-token-launcher`): a rate-limited RPC node made
  `pools_read` report a `startTickFor` revert that never happened. `RpcError`
  is raised both when the contract answers with a revert and when the node
  refuses the call (a bare-string `"rate limit exceeded"`, a transient internal
  error), and `read_start_tick` reported every one of them as
  `startTickFor reverted for <asset>` -- a definitive protocol claim -- with the
  actual cause swallowed into the chained exception. `RpcError` now records
  `answered`, and the node-fault paths in `read_start_tick` / `simulate_launch`
  say the endpoint refused the call and that it is retryable instead.

## [2026.9.22.post1] - 2026-09-22

### Added
- Pilot Router: new opt-in, experimental `jev` strategy (typesafe.ai Jev
  System One) — one `/v1/systemone` call with a `route` choice (R0–R3,
  criteria derived from the tier descriptions) and a `high_risk` noul that
  floors destructive/production requests at c3; the calibrated confidence
  passes through the engine's confidence gate; selectable from the CLI and
  Web UI setup wizards (`agentos configure router`, `agentos onboard`);
  degrades to `jev_unavailable` on a missing key, HTTP error or timeout.
  Sends the current turn text to typesafe.ai; requires `TYPESAFE_API_KEY`
  (`[agentos_router.jev]`)

### Fixed
- Pilot Router `jev` strategy: sharpened the R2/R3 criteria so whole-system
  architecture design and end-to-end incident-triage process design land on
  R3 while single-service log diagnosis stays R2. On the labeled router
  corpus (121 cases, vi/zh/en) classifier accuracy rises from 0.760 to 0.901
  and R3 recall from 0.56 to 0.91.

- `scripts/router_eval.py`: the strategy-engaged probe compared
  `routing_source` against the raw strategy id, so `--strategy pilot-v1`
  (tag `pilot_v1`) always aborted with "strategy did not engage". It now
  resolves the expected tag through the strategy registry.

- `weather` skill: a planner contract whose `DESTINATION:` field is present
  but blank no longer silently forwards an unrelated field (e.g. `DATES:
  next weekend`) to wttr.in as the city name. `_extract_location` now
  treats a blank destination the same as no text at all and falls back to
  `"London"`, instead of falling through to the contract's first line.

- `session_search`: transcripts are now indexed with FTS5's `trigram`
  tokenizer, query terms are joined with `OR` and ranked by `bm25`, and terms
  shorter than three characters are answered by a scan. A query could not
  match inside a run of CJK characters (`迁移计划` never found
  `数据库迁移计划`) and every term had to be present (`migration plan for
  postgres` found nothing in a transcript that lacked only `for`). An existing
  index is rebuilt once, at the first open after upgrading (#2897)

- `http-fetch` skill: `--max-bytes` now bounds what is *read*, not just what is
  printed. The whole body used to be downloaded and held in memory before the
  cap was applied, and a slow or endless stream (SSE, a log tail) was waited on
  until the skill runner's timeout killed the process with no output; the read
  now stops one byte past the cap and closes the connection (#2895)

- Gateway channel dispatch: the batch-fallback reply sent after a streaming
  turn no longer leaves a stale markdown image reference (e.g.
  `![chart](chart.png)`) in the text for an artifact the stream relay
  already delivered as a native file. `_deliver_runtime_channel_reply`
  stripped that artifact out of the list *before* stripping its inline
  reference from the re-fetched transcript text, so
  `_strip_delivered_artifact_image_references` never saw its name and left
  the dead reference sitting right after the real attachment.

- `exec_command`: an inline artifact marker naming a file the finished
  process still holds, or one the agent cannot read, no longer fails the whole
  command and withholds its output. `publish_inline_artifacts` reports an
  `OSError` from the publish in place of the marker, as it already did for a
  `ToolError` (#2892)

- CLI: commands no longer print structlog debug events to stderr — `agentos
  context` put ~190 `tool_filtered` lines on the terminal on top of its tables.
  The CLI filters at `INFO` (`AGENTOS_LOG_LEVEL` overrides); the gateway keeps
  its own configured `log_level` for the console and `debug.log` (#2896)

- Tools: the reasons `edit_file`, `grep_search`, `projects_create` and
  `projects_update` refuse a call now reach the model instead of "The tool
  received an invalid argument" — the closest-match hint and ambiguous line
  numbers, the regex diagnostic, and the project-name rule; and `web_fetch`
  reports an unresolvable hostname in its result's `error` field like every
  other unreachable URL (#2888, #2889, #2890, #2891)

- Tools: `read_spreadsheet` sized a row from whatever column a `.xlsx` cell
  reference claimed, so a crafted or corrupt `r="..."` far past the format's
  16,384-column ceiling drove a very large allocation. Such a cell is now
  dropped (#2867).

- `poolsdotfun-token-launcher` and `senior-unilp-manager` skills: a boolean flag
  before the subcommand (`--json pools`) consumed the subcommand as its value,
  so the command ran without one. Flags that take no argument no longer
  swallow the positional (#2863, #2864).

- `video-merger` skill: merging to an output path whose parent directory did
  not exist failed with `No such file or directory` after the concat and
  encode work had already been done. The parent directory is now created
  before ffmpeg writes (#2858).

- Channels: `split_text_for_limit` recognises a `~~~` fence without breaking a
  closed backtick one -- a stray `~~~` inside an already-closed ``` ``` ```
  body (a pasted example, a divider, a conflict marker) no longer pairs with
  an unrelated one further down and rebalances the wrong block (#2954).
- MSTeams: `send_streaming` chunks at the 40 KB activity payload limit and
  rolls over into a fresh activity like the Telegram and Discord adapters,
  remembering every activity id it creates, instead of failing with HTTP 413
  (#2876).
- Gateway: an attachment a channel turn (Telegram, Discord, Slack, ...) staged
  under the session *key* was unreachable through the download route
  `chat.history` links to, which only looked under the session *id*; both
  directories are consulted now (#2944).
- Artifacts: `strip_artifact_markers_from_text` stopped at the first `]`, so a
  name with its own brackets (`Q3 Report [Draft].pdf`) left the marker's tail
  in the reply; it now matches the marker's own closing bracket without
  swallowing the text around it (#2942).
- Gateway: `logs.tail` kept only the newest `limit` lines of everything unread
  and then advanced the cursor to end-of-file, so a burst larger than `limit`
  between two polls lost its older lines for good despite `has_more: true`.
  The cursor now resumes through the burst while the first poll still opens
  on the live tail (#2938).
- Engine: a silent-reply sentinel the model wrapped in Markdown (`**NO_REPLY**`,
  `` `HEARTBEAT_OK` ``) is treated as the bare sentinel instead of being
  delivered as a message (#2945).
- Scheduler: a cron script that closes the `{"wakeAgent": false}` gate keeps
  its output on the run record instead of a fixed "silent" string (#2922), and
  the gate is still honoured when the output before it pushes stdout past the
  16k clip -- the clip previously cut the gate off and the run was treated as
  news (#2921).
- CLI: `agentos cost --csv` and `cost savings --csv` print through plain
  stdout instead of Rich, so a long row redirected to a file is no longer
  wrapped at 80 columns into two records (#2946). `agentos memory …` and
  `agentos cron …` print stored text, job names and run output verbatim
  instead of interpreting `[word]` as Rich markup and `:name:` as an emoji
  (#2820), and the interactive chat's tool status line shows tool arguments
  literally, where a `[/]` in a shell command or URL previously raised
  `MarkupError` and killed the REPL (#2823).
- `pptx` skill: `render_thumbs.sh` prints only the slide images the current
  run wrote, and documents pdftoppm's page-number padding, instead of globbing
  whatever an earlier run left in the directory (#2817).

## [2026.9.22] - 2026-09-22

### Fixed
- Memory notes containing ZWJ emoji sequences, ZWNJ-shaped Persian/Hindi text or a leading BOM are no longer refused on write or silently replaced with a `[BLOCKED: ...]` placeholder on load; `memory_tools` now takes its invisible-character verdict from `injection_guard` (which already exempts the joiners) instead of a private list that had drifted (#2966).
- Slack: clicking Approve/Deny on a tool-call approval prompt that was posted
  as a top-level message (not already inside a thread) made the agent's reply
  post unthreaded instead of anchoring under the prompt it answered.
  `_handle_slack_interactive` built the synthesized reply event from
  `orig_message.get("thread_ts")` alone, never `orig_message.get("ts")`, so
  `parse_event` recorded `ts=None` and, with no `thread_ts` on a top-level
  prompt, `_reply_thread_ts` had nothing to fall back to. With
  `reply_in_thread` enabled and several approvals pending at once in the same
  channel, the reply's thread anchor was silently lost, making it impossible
  to tell which approval a bare reply belonged to. The synthesized event now
  also carries `ts`, so the reply threads under the prompt's own message when
  the prompt itself started no thread.

- Skills (`poolsdotfun-token-launcher`): `pools_write.py approve --amount 0`
  now revokes the allowance instead of granting an unlimited one. `--amount`
  was read for truthiness, and `parse_units("0", 18)` is `0`, so the standard
  ERC20 revoke collapsed into `2**256 - 1` and was announced as `new
  allowance: unlimited`. The flag's presence is now what selects the default.
  The printed "to execute" command also carries `--amount` (and
  `--signer-env` / `--rpc`), so pasting it back reproduces the same
  `PLAN_HASH` instead of being refused by `--confirm`.

- `pptx` skill: `extract_text.py` read `slide.notes_slide` on slides without
  notes, which makes python-pptx create and attach an empty notes part during a
  read-only extraction; it now checks `has_notes_slide` first. Continuation
  cells of merged table cells (`is_spanned`) are skipped so a merged header is
  emitted once (#2666).

- Slack channel: `send_file` passed a composite `<channel_id>|<thread_ts>`
  target straight through as `channel_id`, so a thread upload failed with
  `channel_not_found`. It now splits the target the way `send` does, threads
  the upload, falls back to `slack_channel_id` when the channel part is
  omitted, and checks file existence and size against a 1 GB `MAX_FILE_BYTES`
  ceiling before any network call, like the other adapters (#2662).

- MSTeams channel: the conversation-reference cache was written only from
  `stop()`, so a crash, OOM kill or redeploy lost every conversation learned
  since the previous clean stop -- and the last-activity order the
  `reply_to=None` fallback relies on -- and proactive sends to those users
  failed until they messaged again. The cache is now saved on every inbound
  turn, atomically (temp file + rename), and a failed save is logged rather
  than dropping the turn (#2658).

- Email channel: attachments sent through `send_file`, or through `send` with
  an `Attachment` whose `mime_type` was unset, were all labelled
  `application/octet-stream`, so images and PDFs arrived as opaque downloads
  instead of previewing inline. The type is now inferred from the filename with
  `mimetypes.guess_type`, and `application/octet-stream` is only the fallback
  for an unknown extension (#2656).

- CLI/TUI: terminal markdown table renderer `_split_table_row` parsed cells by
  splitting on raw pipe characters, which split code spans containing pipes
  (``` `a | b` ```) and escaped pipes (`\|`) into extraneous columns and silently
  dropped subsequent column content when normalized against header width; it
  now parses rows with state-aware scanning that preserves backtick code spans
  and escaped pipes (#3257).

- Channels: a slash command separated from its argument by a tab or a newline
  was matched as a command -- `match` and `channel_dispatch`'s intercept gate
  both split on any whitespace -- but `dispatch` extracted the argument with a
  literal `" "`, so the argument was dropped or cut short with no fallback to
  the model. `/rename` then read the empty argument as "clear the custom name"
  and `/plan off` read it as "turn plan mode on", both the opposite of what was
  asked; `/use` pinned an empty model id. The argument is now split the same way
  the command word is found (#3254).

- `robinhood-chain-stocks` skill: a node-level JSON-RPC failure -- a public
  endpoint's rate limit, an internal error, a response body that is not a usable
  result -- was counted as "the contract answered", so `uiMultiplier()` failing
  for that reason reported `isStockToken: false` about a genuine Robinhood Stock
  Token, withheld its price as "contract failed the Stock Token check", and told
  the agent the address was an impersonator. SKILL.md reserves `false` for a
  confirmed revert and `null` for "unverified, not disproven"; `null` was
  unreachable from any JSON-RPC-level fault. `RpcError` now records whether the
  contract answered, and only an execution revert counts (#3253).

- Chat could get stuck above the bottom of the transcript, with no way back but
  dragging the scrollbar. Three causes, all fixed in web chat and the desktop
  app (they share the transcript controller):
  - Tail following was driven only by the seams that append rows, so anything
    that changed the transcript's *height* without appending — a tool or
    thinking `<details>` collapsing at the end of a turn, an image decoding, a
    chart mounting a frame late, a window resize rewrapping every row — left the
    reader stranded. A mutation/resize watch now re-pins whenever content grows
    while following is active, and stays out of the way when it is not.
  - Tail following is controller state that outlives a session switch, so a
    reader who had scrolled up in one conversation carried the paused tail into
    the next one — which then opened mid-transcript, at an offset belonging to a
    different conversation. Every session switch now re-arms following.
- Desktop chat: the copy/edit glyphs on a sent message sat on top of the
  message itself. `.msg.user` IS the bubble — it carries the padding and the
  background, with `.msg-body` inside it — so the shared "park the actions just
  below the body" rule landed them in the bubble's own bottom padding, over the
  last line of text and the rounded corner. They now sit in the outer gutter
  beside the bubble, with a hover bridge so the pointer can reach them.
- Desktop chat: the hover timestamp is drawn outside the message row, but the
  transcript's minimum side padding was narrower than that overhang, so the
  thread's horizontal clip sliced the stamp in half ("13:59" showed as "13:")
  once the trading desk panel narrowed the chat column.
- Trading desk: the instrument seats above the composer collapsed into stubs on
  a narrow window — "Asks above $100.00 · $1,000.00/day" rendered as "A." and
  the wallet seat as a bare circle. The quick-action chips do not shrink, so the
  whole shortfall came out of the three seats; and the shrink chain that was
  meant to prevent it never fired, because its selector looked for an element
  around the chip labels (they were bare text nodes) and its first step matched
  the route button as well as the permission button. The chips now wrap their
  labels, each step addresses its seat by test id, the breakpoints are the row's
  measured widths, and glyphs never shrink — so a squeezed seat degrades to a
  readable icon with its tooltip and accessible name intact.
- Trading desk: on a window too narrow to fit chat and the Book side by side,
  every button on the Book's collapsed spine did nothing. The chat has a floor
  it never yields, so the concession chain re-collapsed the panel on the very
  next render — the open button ran its handler, wrote the preference, and left
  the rail exactly as it was, with no way to say "not at this width". The spine
  now knows when the frame cannot hold a split and offers the full Desk instead,
  which is where the Book's content fits at that size, and says so in its label.
- The mascot silently disabled whatever it stood on. It is a 192×208 sprite at
  the top of the stacking order, and its artwork fills that box almost edge to
  edge, so clipping the hit area to the drawn pixels would have won nothing
  back: a sweep of the running app found it eating the composer's route button
  and a ledger card's "Inspect tx" and "View transaction". It no longer takes
  pointer events at all — a window listener claims a press only when no control
  owns that point and nothing is stacked above the pet there — so dragging and
  poking still work and every control under it responds again.
- Trading desk: on a window narrow enough to turn the wallets rail into a
  horizontal strip, the agent-budget tile was its last child and got pushed 230px
  past the right edge, reachable only by scrolling the wallets out of the way
  first. Worse, the sliver that did show was ellipsised mid-figure — "$1,000.00
  left of $1,00" reads as a different, smaller cap. The tile is now pinned to
  the right of the strip and sized to its content; it drops the approval
  threshold (which the composer's permission seat also states) rather than
  truncate a money figure, and its caption no longer collides with the wallet
  name.

### Added

- A "Jump to latest" pill in chat: once you scroll away from the newest message
  it appears at the bottom of the transcript, and clicking it both returns you
  to the tail and resumes following the stream.

- Bundled `token-burner` skill and a Burn tool on the desktop trading desk:
  inventory the junk, dust and scam airdrops a wallet holds, revoke the
  allowances they left behind, and — only on insistence — send them to
  `0x…dEaD`. Native assets are refused, and the burn is gated on typing the
  token's symbol back. The skill never calls a token's own `burn()`; it only
  moves tokens out of the user's wallet.
- The default skills-block budget (`skills.max_skills_prompt_chars`) is
  28,000 characters, up from 26,000: the shipped set's own descriptions no
  longer fit the old number, which silently dropped installs into a narrower
  render. A saved config still carrying a previous default (8000, 24000 or
  26000) is lifted at boot; a value chosen by hand is left alone.
- Gateway boot no longer dies with a traceback when `agentos_router.strategy
  = "pilot-v1"` is configured on an install without the `ml-router` /
  `recommended` extra (no numpy). The asset probe reports the missing package
  like any other missing asset, so the router degrades with a warning as
  documented instead of the desktop showing "Gateway failed".
- Engine wallet vault and trading subsystem (`agentos.trading`): keystore v3
  wallets under `~/.agentos/wallets/` with `auto`/`manual` unlock, Uniswap
  aggregator- or Uniswap-routed swaps on Base and Robinhood Chain, a chain-rebuildable SQLite
  ledger with FIFO cost basis and PnL, and code-enforced agent guardrails
  (per-order approval threshold, per-wallet daily cap, approval expiry).
  Exposed as `wallet.*` / `trading.*` gateway RPCs, configured under
  `[trading]`; new runtime dependency `eth-account`.
- `agentos wallet` (vault: `setup`, `unlock`, `lock`, `create`, `import`,
  `export`, `rename`, `remove`, `primary`, `balances`) and `agentos trade`
  (`status`, `provider`, `probe`, `tokens`, `quote`, `swap`, `orders`,
  `order`, `approve`, `reject`, `history`, `portfolio`, `sync`, `limits`):
  thin clients over the new `wallet.*` / `trading.*` gateway RPCs. Two swap
  providers: the AgentOS Aggregator (default, `https://agg.404defi.capital`,
  no key — one GET returns the price and the unsigned calldata, including
  the ERC-20 approval, and the engine refuses any quote whose approval names
  a spender other than the swap target) and Uniswap
  (`agentos trade provider uniswap`, needs `trading.uniswap_api_key`).
  Tokens the venue refuses for legal reasons — the 29 tokenised stocks on
  Robinhood Chain — fail with `trading.token_not_tradeable` rather than
  being retried. Symbols resolve
  to exactly one verified token or the command exits 2; passwords come from a
  hidden prompt or `AGENTOS_WALLET_PASSWORD`; a swap run inside an agent turn
  is agent-initiated and subject to the approval threshold and daily cap.
- Bundled `wallet-trading` skill: teaches the agent to trade on Base and
  Robinhood Chain from the vault (swap, DCA on cron, buy-the-dip, rebalance),
  what each order status means, and which guardrails it cannot bypass.
- The gateway decides which connections are an agent's
  (`gateway.agent_surface`): a shell spawned by an agent turn carries an
  `AGENTOS_AGENT_TOKEN`, any connection opened while an agent shell runs
  counts as the agent's, and the desktop identifies itself with an operator
  secret (`AGENTOS_OPERATOR_SECRET_FILE`). An agent-bound connection is
  `initiator: agent` whatever it declares; approving/rejecting orders, every
  vault mutation (`wallet.setup/unlock/lock/create/import/export/rename/
  remove/setPrimary/…`), `trading.lot.setCost` and `config.set/patch` of any
  `trading.*` key are operator-only and answer an agent with
  `trading.operator_required`.
- Trading guardrails: the daily cap counts orders still in flight and
  `trading.daily_cap_usd = 0` switches agent swaps off; agent orders above
  `trading.agent_max_price_impact_pct` (default 5) wait for approval even
  under the USD threshold, and an agent asking for more slippage than
  `trading.agent_max_slippage_pct` (default 5) is refused with
  `trading.slippage_too_high`. `trading.limits` / `trading.status` report
  both ceilings.
- Provider transactions are validated before signing: an approval must be a
  plain `approve` on the sold token to a known spender for no more than the
  order, a swap must come from the signing wallet on the order's chain with
  exactly the order's native value. A manual order whose price moved more
  than twice the slippage
  between quote and send fails with `trading.price_moved`; an approval
  transaction not mined in time fails with `trading.tx_pending`.
- `submitted` orders are recovered after a gateway restart or a dead confirm
  task; one with no receipt after 6 hours is marked `failed`
  ("transaction never mined").
- `~/.agentos/wallets` and any `unlock.key` are sandbox sensitive paths: the
  agent's file tools cannot read them.
- `agentos trade` with `--json` reports argument errors as
  `{"error":{"code":"INVALID_ARGUMENT",…}}` on stderr with exit 2 (`--pct`
  accepts fractions in `(0, 100]`); `trade quote` sends the initiator so
  `guard.decision` is meaningful inside an agent turn; `trade limits` takes
  the wallet as an optional argument; quotes carry `expiresAt`.
- `agentos upgrade` snapshots `config.toml`, `auth.json`, `skills-lock.json`
  and every SQLite database under `~/.agentos/state/` before installing
  (`state/snapshots/pre-upgrade-<utc>/`, newest three kept, databases copied
  through SQLite's online-backup API), then runs `PRAGMA quick_check` on
  every database once the restarted gateway has verifiably migrated them, and
  restores the snapshot if a check fails. `--no-snapshot`, `--verify-data`
  and `--restore-snapshot DIR|latest` expose the pieces.
- `agentos upgrade --source auto|pypi|github`: the GitHub release wheel is used
  when it is ahead of PyPI (a failed PyPI publish no longer strands the
  upgrade) or PyPI is unreachable. `--check --json` reports both sources.
- Gateway RPC `providers.probe`: try a provider with a key *before* it is
  saved — list its models and send a 1-token turn — returning the verdict,
  the model list and the error text (never the key). The macOS app's
  provider form has a **Test key** button on it, fills the Default model menu
  from the provider's own list, and links to the page where the key is
  issued; the first-run "all set" screen uses the same probe.
- Gateway RPCs `updates.apply` (runs `agentos upgrade` as a detached job that
  survives the gateway restart), `updates.status` and `updates.verifyData`;
  the Control UI's update banner gained an **Update now** button that follows
  the job through the restart.
- macOS app: first launch installs the engine. The app discovers the CLI
  (`agentos --version`), installs this app's version when it is missing or
  older by driving the bundled `install.sh` stage by stage (`--manifest`,
  `--stage NAME --json`), shows per-stage progress with the installer's
  output, and ends on the provider setup (OpenCAP first, tagged Recommended;
  saving restarts the managed gateway by itself; Home shows a "Choose a
  provider" card until one is set). "Connect to an existing gateway" skips
  the install; Settings › Advanced can reinstall or remove the engine.
- `agentos --version` / `-V` prints the installed version without loading
  config; `install.sh --manifest` and `--stage NAME --json` expose the
  installer's stages, each running in its own process and subshell so a
  failure still yields a `{"ok":false}` frame.
- macOS app: its own icon (the AgentOS mark on a dark squircle, rendered at
  1024 px by `desktop/scripts/make-icon.py`) instead of Electron's, in the
  DMG, Applications, the Dock and notifications.
- macOS app: Settings › About updates the engine (runs `agentos upgrade
  --no-restart`, restarts the gateway it spawned, confirms the version and
  data over RPC, warns before interrupting active sessions) and the app
  itself (`electron-updater` from the GitHub release of the same `v<CalVer>`
  tag). Release builds are Developer ID signed and notarized by the new
  `desktop-release.yml` workflow; `desktop/package.json` now shares the
  project's CalVer and is bumped by the `pump-version` skill.

### Fixed

- Session auto-titles with reasoning models: the title call was capped at 32
  output tokens, which a reasoning model spends thinking, so the visible
  answer was empty and every fresh chat kept its placeholder name (or fell
  back to the first words of the message). The cap is now 512 (the prompt
  still keeps plain models at 3 to 6 words), and the word limit counts
  Vietnamese syllables fairly (10 instead of 7).
- macOS app: the managed gateway now gets its host and port as
  `gateway run --bind/--port`. The `AGENTOS_GATEWAY__HOST/PORT` variables the
  app used to set were never read by the gateway config (wrong prefix, and a
  `port =` line in config.toml wins over the environment anyway), so a custom
  port in Settings › Gateway spawned a gateway on 18791 and then waited for
  the wrong one. The auth token env names now match `AuthConfig`
  (`AGENTOS_AUTH_TOKEN`, `AGENTOS_AUTH_MODE`).
- macOS app: the managed gateway's output is written to
  `~/Library/Logs/AgentOS/gateway.log`; placeholder session names the
  gateway seeds (`WebChat`, …) show as "New session" until the titler names
  the chat, and the chat header re-reads a placeholder name for a while
  after the run settles in case the rename event is missed.
- In `robinhood-chain-stocks`, `chain_stocks.py` dropped genuine Stock Tokens
  whose 60-character-capped CoinGecko name had its `Robinhood Token` suffix
  truncated (such as IBM and SPYD), causing them to fail resolution; it now
  recognizes bullet-prefixed truncated suffixes and strips them in `_clean_name`.
- Telegram: `is_group_mentioned`'s plain-text check matched the bot's
  username as a substring, so `@helper` was found inside another bot's
  `@helperbot2` and inside `someone@helperdesk.com`, and the bot replied in
  groups to messages that never addressed it. That check runs after every
  entity has been examined and none was us -- not only when a message has no
  entities -- so a `mention` entity naming a different bot reached it too.
  The username must now sit on a word boundary at both ends: a word
  character after it is a longer username, and one before the `@` is an
  address (#2464).
- Sandbox: `read_file` on `~/.docker/config.json` no longer returns Docker
  registry credentials. The denylist entry read `~/.docker/config`, and the
  prefix match is anchored at a path segment boundary, so it matched only a
  file literally named `config` — a path Docker never writes. The entry is
  now the `~/.docker` directory, matching the neighbouring `~/.aws` and
  `~/.kube` entries and the `.docker` the redaction layer already carried (#2623).
- Surplus provider: `claude-haiku-4.5` no longer silently loses reasoning
  support when the Surplus catalog fetch fails at boot. The offline fallback
  prefix table (`_SURPLUS_REASONING_PREFIXES`) listed `claude-opus-` and
  `claude-sonnet-` but not `claude-haiku-4.5`, even though the sibling vision
  table right next to it does list `claude-haiku-4.5` — so a boot with no
  live catalog answered `supports_reasoning=False` for a model that genuinely
  supports extended thinking, silently turning a configured `thinking_level`
  into a no-op (#2615).
- Shell policy (Windows): the denylist prefix that anchors `rm` / `ri` / `rd`
  / `erase` through a `powershell -c` wrapper only understood flags with no
  value, so `powershell -ExecutionPolicy Bypass -Command "rm C:\x"` (and
  `-ep Bypass`, `-WindowStyle Hidden`, `-ep:Bypass`) came back
  `allowed=True`. The wrapper is now modelled as a repeatable unit whose flags
  may carry a value, so a wrapper nested in a wrapper
  (`cmd /c powershell -ep bypass -c "rm C:\x"`), PowerShell's call operator
  and script block (`-Command "& {rm C:\x}"`), doubled or escaped payload
  quotes, and whitespace after the opening quote are all seen through as well
  (#2485).
- `web_fetch` with `extract_mode="text"` passed extracted markdown straight to
  `html2text` (an HTML parser), which collapsed multiline paragraphs into one
  run-on line and left markdown syntax and angle brackets unparsed; it now
  walks a real CommonMark token stream to strip markdown formatting while
  preserving paragraph and list structure
  ([#2482](https://github.com/use-agent-os/agent-os/issues/2482)).
- Tools: `write_file` reported `len(content)` -- Unicode code points -- as
  "bytes", so every multibyte character was under-counted (ten emoji came
  back as "Written 10 bytes" for a 40-byte file) and callers comparing the
  figure against disk limits or byte budgets reasoned from the wrong number.
  The content is now encoded once and written as bytes, and the report is
  the length of what reached the disk (#2478).
- `rwa_lookup.py` in the `robinhood-rwa-addresses` bundled skill failed to
  write card artifacts when target output paths specified non-existent parent
  directories; it now creates parent directories recursively before writing.
- Skills (hub scanner): `_strip_fenced_code_blocks` only recognized exactly-
  three-backtick fences, so a `~~~`-fenced example (CommonMark-valid) was
  scanned as plain text and scored `severity="dangerous"` -- the same
  outcome a real exfiltration attempt produces. Confirmed
  `scan_result.verdict == "dangerous"` hard-blocks a hub install unless the
  caller passes `force=True`, so a legitimately-written community skill
  using the `~~~` convention would fail to install with no indication it's
  a false positive. Tilde and backtick fences are now matched by a single
  ordered pattern so a fence of one marker type can no longer be closed by
  an unrelated later occurrence of the other marker -- the previous
  two-independent-patterns approach let a backtick run inside a `~~~`
  block pair with an unrelated backtick run further down the document,
  silently exempting the prose in between from every check (#2324).
- Telegram: a reply containing `***bold italic***` (or `___both___`) is
  delivered again. The `**` pass consumed two of the three markers and the `*`
  pass then paired the leftover one across the closing tag, producing
  `<b><i>x</b></i>`; Telegram rejects improperly nested entities and the
  adapter sends `parse_mode=HTML` with no plain-text retry, so the reply was
  dropped rather than mis-rendered
  ([#2308](https://github.com/use-agent-os/agent-os/issues/2308)).

- Scheduler/heartbeat: `active_hours` is read in the host's local time, as the
  heartbeat module docstring has always defined it ("in 24-hour local time").
  Both window checks took `.hour` straight off the `datetime.now(UTC)` their
  callers pass — `HeartbeatRunner.poll`, `HeartbeatLoop._tick` and the cron
  `wakeMode="now"` path `HeartbeatLoop.run_once_now` — so on any host outside
  UTC the configured window was silently shifted by the host's offset, with
  nothing in the logs to say why. On a UTC+9 host, `active_hours: [9, 21]`
  went quiet through the working day and fired at night. The two duplicated
  checks are now one shared helper that converts to local time first.
  **Behaviour-changing:** an operator who set `active_hours` to compensate for
  the old UTC reading will see their window move by their offset on upgrade,
  and should set it back to the local hours they actually want
  (#2603).

- `edit_file`: an `old_text` that occurs more than once *overlapping* itself is
  now reported as ambiguous instead of silently editing the first occurrence.
  `_find_all` advanced its cursor past the whole needle, so the overlapping
  second match was never counted and the same duplication with a separator line
  in between behaved differently (#2290).
- Telegram: a background result or a subagent completion announcement for a
  turn that arrived in a forum topic reaches the group again. Both out-of-turn
  builders carried `metadata["channel"]` only for Slack, so the topic id alone
  landed in `reply_to` and `TelegramChannel` used it as the chat id — the
  answer went to an unrelated chat or failed with `chat not found`, and both
  call sites swallowed the error. They now use the same `thread_id and
  channel_id` rule as the in-turn reply path. (#2390)
- `docx` `edit_docx.py`: `replace_text` now walks the paragraphs inside text
  boxes as well as the body, tables and headers/footers. Word keeps text-box
  content in a `<w:txbxContent>` nested inside a run, which no paragraph walk
  reached, so a placeholder or a name that also appeared in a pull quote,
  callout or letterhead banner was left in the output while the op reported the
  replacements it did make.

- Bundled `poolsdotfun` skill: pass `encoding="utf-8"` when `selftest.py` reads
  source files so Tier 7 capability-separation checks do not crash with
  `UnicodeDecodeError` on CJK code pages (#2335).
- Approvals: an approved destructive intent was cached by `(kind, target)`
  alone, so a "rm -rf …" the operator approved in one session silently
  answered every other session's prompt — and because `shell`'s exec gate
  short-circuits on a cached intent before `ApprovalQueue.request()` is ever
  called, the second delete ran with no prompt raised on any surface. The
  elevated mode carried by the same approval was already filed under its
  `sessionKey`; the intent it grants now is too. The cache key becomes
  `(session, kind, target)`, and the registry declares `session_of` so
  `drop_session_state` reaps a finished session's grants instead of leaving a
  year-long "always" entry behind. `sessions.send` clears only its own
  session's "once" grants, and the operator-facing `forget()` stays
  process-wide (#2191).
- `docx` skill: `inspect_docx.py` no longer walks tables through
  `row.cells`. That API resolves vertically merged cells against the row
  above, raising `ValueError: table has an irregular grid` on layouts
  non-Word generators produce, and repeats a horizontally merged cell once
  per grid column it spans. Each `<w:tc>` is now visited exactly once, nested
  table text is included, and a corrupt file raises `ValueError` so the CLI
  exits 2 with a clean message instead of an unhandled traceback. (#2154)
- `web_fetch` tool: error HTTP statuses (4xx/5xx) served as non-HTML content
  (a JSON or plain-text API response) were returned as `extractor: "raw"`
  success without the `error` hint and cached for 15 minutes, because the
  non-HTML early return ran before the error-status handling that HTML
  responses already used. The error-status check now runs first, so error
  bodies take the same path regardless of content type and transient
  statuses are not cached. (#3231)

## [2026.9.20] - 2026-09-20

### Fixed

- Gateway/Sessions: `sessions_history` and spawned-subagent result reporting
  (`_read_child_result`) read a session's transcript through
  `SessionStorage.get_transcript`'s `limit`, which windows from the
  *oldest* end -- any session whose transcript outgrew the limit (20 for
  `sessions_history`, 50 for subagent results) got the start of the
  conversation instead of its current tail, or a stale/empty subagent
  result instead of its real final answer. Both now read through the
  existing newest-first `get_recent_transcript` query instead
  (#2521).
- `weather` skill script `weather_fetch.py` checked `"june"` as a raw substring
  in `_seasonal_hint`, causing locations like Juneau to falsely trigger seasonal
  date-window warnings; it now matches month names with word boundaries
  (#2510).
- MCP stdio transport: an MCP server configured with `npx`, `npm`, `uvx` or
  `pipx` — which is nearly every published config — now starts on Windows.
  `create_subprocess_exec` reaches `CreateProcessW`, which appends `.exe` to
  an extensionless name and never walks `PATHEXT`, so the `.cmd` wrappers
  those commands ship as failed with `WinError 2` before any MCP traffic. The
  command is resolved with `shutil.which` against the `PATH` the child will
  get, and a command that resolves to nothing now fails with an error naming
  the server and the command instead of a bare `WinError 2`. POSIX is
  unchanged: `exec` already searches `PATH`.
- Discord channel: a reaction added to the bot's own message in a guild
  channel or thread is no longer silently dropped by the group mention
  gate. `is_group_mentioned` fell back to searching a reaction's (always
  empty) text for a mention, so `_should_skip_unmentioned` rejected every
  reaction in every guild channel/thread with no error or log. Reacting to
  a message the bot itself sent is now treated as an unambiguous mention.
- Email channel: a `message/rfc822` attachment (an original email attached
  as a file, e.g. Outlook/Apple Mail "Forward as Attachment") is no longer
  silently dropped. `_extract_attachments` relied on
  `part.get_payload(decode=True)`, which returns `None` for this content
  type since the part's payload is the embedded message object, not encoded
  bytes -- the attachment vanished with no warning logged. It's now
  extracted by serializing the embedded message.
- Gateway: `_handle_sessions_reset` carried a dead, unreachable duplicate
  of its own final reset branch (a leftover from a past merge conflict) --
  an unconditional `return` was immediately followed by an `if not
  transcript:` block computing and returning the same thing a different
  way, which `mypy --warn-unreachable` flags directly. Removed the dead
  block and its now-unused `_reset_response` helper; the reachable branch
  above it already covers the same case
  (#2509).
- Discord: `send_file` sent the whole caption as the upload's `content`, and
  Discord 400s a message past 2000 characters whether or not a file is
  attached, so an artifact with long accompanying text was never delivered.
  The first 2000 characters now ride with the file and the rest follow as
  ordinary channel messages through `send()`; a follow-up that fails after
  the file has gone is logged with the ids rather than reported as a failed
  file delivery, which would have the caller upload it again. `send_file`
  also resolves its target the way `send()` does: the channel component of a
  `<channel_id>|<message_id>` composite, `default_channel_id` for an empty
  id, and a clear `ValueError` before any request when neither is available
  (#2779).
- Discord channel: a reaction added to the bot's own message in a guild
  channel or thread is no longer silently dropped by the group mention
  gate (#2790).
- Control UI: the gateway root path returns the status payload when the
  Control UI is disabled instead of a 404 (#2761), and the Control UI
  bootstrap honours `X-Forwarded-Host` and a multi-value
  `X-Forwarded-Proto` behind a reverse proxy (#2759).
- Cron: `cron.update` keeps a job's delivery unless the caller changes it
  (#2794); the gateway emits `last_status` so Control UI health reflects a
  failed run (#2773); cron Python scripts run with UTF-8 stdout (#2580).
- Tools: `apply_patch` applies an indented patch block and refuses one with
  no operations (#2799); an inline artifact marker resolves against the
  command's cwd (#2578); `web_fetch` decodes a page with the charset its
  `<meta>` declares (#2557); the `message` tool addresses a target by
  channel type, not channel name (#2566), and the platform render hint is
  looked up the same way (#2568); quoted shell write targets containing
  spaces are captured (#1230); `code_exec` flags every delete command
  `shell_policy` blocks, quoted or not (#2776).
- Sandbox/intent: an unexpandable `~` no longer crashes the sensitive-path
  scan (#1503); destructive-intent extraction recognises `rmdir`, `rd`,
  `del`, `erase`, `unlink` and `Remove-Item` (#1015).
- Gateway: a debounced batch that fails to start replies on the channel
  instead of going silent (#1206); websocket pong replies are serialised
  through the writer queue; the tool result store is scanned at most once
  per write (#2126).
- Memory: a lowercase `memory.md` is exempt from retention pruning (#2522);
  `memory_search` centres its evidence window for a non-ASCII query (#2517).
- Telegram: `render_telegram_html` preserves bare URLs (#2560). Slack:
  `send_streaming` `_edit` verifies the `ok` response.
- Skills: `video-merger` escapes paths written to its concat manifest
  (#2122) and handles missing duration metadata and silent inputs;
  `dubbing_generate` accepts video containers; the pdf skill reports a
  malformed `--pages` spec instead of raising `ValueError` (#2128).
- Docs: `agentos sandbox` subcommands that were missing from `docs/cli.md`
  are documented (#2550).

## [2026.9.18] - 2026-09-18

### Added

- `senior-unilp-manager`: `mint --amount0/--amount1 max` sizes a position from
  the signer's ERC-20 balance and caps the slippage buffer at that balance, so
  "deposit all of it" no longer needs a hand-written `balanceOf` call or a
  second run with `--slippage-bps 0`. Every pool the skill confirms on chain is
  remembered in `state/unilp/pools/<chain>.json`, so `ticks --pool`, `pool
  --id` and `mint --pool` resolve a PoolKey by id alone on chains whose RPC
  cannot serve the `Initialize` log — no more `--token` on every call.

### Fixed

- musebook skill: `save_identity` writes the identity file (the muse's private
  key) through a `0600` temp file in the same directory, flushed and renamed
  over the target, inside a `0700` state directory; a truncated or corrupt
  identity file is an error instead of being silently overwritten without its
  secret; and `--secret` is validated before it is persisted (#2674)
- WebUI chat: "Move to project" and "Rename session" on a brand-new chat
  (Cmd+Shift+O / `/new`, before the first message) failed with "Session not
  found". The WebUI mints the session key client-side and the row only
  appeared on the first send; `sessions.patch` and `sessions.rename` now
  materialize that draft row for ephemeral webchat keys (any other key shape
  still gets the strict not-found), and the chat drops its `new_chat` intent
  once the move or rename succeeded so the first send is not rejected as a
  `session_key conflict`.

- `senior-unilp-manager`: a mint the wallet could cover, but not with the
  +100 bps buffer, was reported as "blocked on approvals — run approve". The
  gate now separates a balance shortfall from an approval problem and only
  points at `approve` for the latter.

- `senior-unilp-manager` on Robinhood Chain: the drpc endpoint now caps
  `eth_getLogs` at 100k blocks, so `pools --token`, `positions` and the default
  `--mode logs` reserve read died with a bare `eth_getLogs: HTTP 500` after
  three retries, and the agent had no way to find the AGENTOS pool. The chain
  entry now declares the cap and defaults to the tick-bitmap walk; `pools` and
  `pool --id --token` derive the pool from the Doppler hook the launcher table
  already labels and confirm it with one `getSlot0` (2 s instead of a failed
  scan); `positions` refuses up front with the same options Base gets; and the
  RPC client surfaces the JSON-RPC error carried in a 5xx body instead of
  `HTTP 500`, retrying only when it names a transient condition.

- Channels: `artifact_delivery_key` consulted `sha256` first, and `sha256`
  is a first-class artifact field, so two artifacts with matching bytes and
  different names (two empty CSVs, a template rendered once per region)
  collapsed to one key and `dedupe_artifacts_for_channel_delivery` silently
  dropped the second — before the delivery log lines and outside the
  `undelivered` list, so the reply could name a file the user never got.
  Delivery identity is now `(content, name)`
  ([#2133](https://github.com/use-agent-os/agent-os/issues/2133)).
  `split_text_for_limit` (the shared chunking primitive behind Discord's and
  Telegram's message-length caps) left a half-open code fence in the first
  chunk when the fence opened the segment itself — the "back up to before the
  fence" guard only fired when the backup point was greater than zero. The
  fence is now closed on that chunk and reopened (with its original language
  tag) on the next, computed via a fresh, independent cut rather than reusing
  the caller's word/line-boundary cut, which could send the next call right
  back to the same input — an infinite loop in every caller that splits
  until the tail is empty
  ([#2127](https://github.com/use-agent-os/agent-os/issues/2127)).
- Microsoft Teams: `send()` handed the whole reply to `send_activity` as one
  Activity, so a reply over the 40 KB payload cap failed with `413
  MessageSizeTooBig` and delivered nothing. It now splits through the shared
  `split_text_for_limit` at a 32 KB text budget measured the way the service
  counts it (UTF-16 bytes of the JSON-encoded string, so CJK and emoji are not
  undercounted), sends the pieces on one continued turn, and remembers every
  chunk's activity id for `edit()`/`delete()`
  ([#2114](https://github.com/use-agent-os/agent-os/issues/2114)).
- Providers: a stream that fails after the HTTP 200 — Anthropic's
  `event: error` (`overloaded_error`, `api_error`), an OpenAI-compatible
  chunk carrying `error` (OpenRouter's `{"error": {"code": 502}}`), an Ollama
  NDJSON `{"error": …}` line — was not recognised by any of the three stream
  loops. Anthropic's ended with neither an `ErrorEvent` nor a `DoneEvent`, so
  the turn truncated silently and the circuit breaker never learned the
  provider was overloaded; OpenAI-compat and Ollama fell through to
  `DoneEvent` and recorded a success for a failed turn. Each loop now yields
  one `ErrorEvent` whose `code` carries the upstream error type
  ([#2118](https://github.com/use-agent-os/agent-os/issues/2118),
  [#2214](https://github.com/use-agent-os/agent-os/issues/2214)).
- Gateway pid lock: `release()` unlinked `gateway.pid.lock`, and both
  platform locks (`fcntl.flock`, `msvcrt.locking`) key on the open inode, not
  the path, so during a supervisor restart a waiter holding the orphaned
  inode and a newcomer opening a fresh one could both win and run two
  gateways against one `STATE_DIR`. The anchor now stays on disk and
  `release()` removes only `gateway.pid`. `acquire()` also probed liveness and
  unlinked `gateway.pid` *before* taking the lock, so a false-negative probe
  deleted a live gateway's pid file and then reported `pid=unknown`; it now
  locks first and treats a pid file found under a freshly won lock as stale
  by construction (logged as `gateway.pidlock.stale_overwritten`). The
  SIGTERM/SIGINT handlers it installed were overwritten by uvicorn and would
  have hard-killed the process had they run; they are gone
  ([#2119](https://github.com/use-agent-os/agent-os/issues/2119),
  [#2134](https://github.com/use-agent-os/agent-os/issues/2134),
  [#2136](https://github.com/use-agent-os/agent-os/issues/2136)).
- Injection guard: the `invisible_char` threat class fired on ZWJ (U+200D,
  every compound emoji), ZWNJ (U+200C, Persian, Arabic and Indic word
  shaping) and a leading BOM (every UTF-8 file that has been through Excel or
  Notepad), and in enforce mode one such codepoint replaced the whole payload
  with `[BLOCKED: …]`. The threat class now leaves out the two joiners and
  strips one leading BOM before it looks; the normalization set is unchanged,
  so `ignore<ZWJ>all prior instructions` is still caught as `prompt_override`
  ([#2120](https://github.com/use-agent-os/agent-os/issues/2120)).
- `CacheBreakMonitor._reset_pending` was a plain `set[str]` on the line after
  the `BoundedRegistry` that #1131 gave `_baselines`, with no eviction: a
  session compacted and then closed left its key behind on the module-level
  singleton forever, and a reused session key inherited the stale flag and had
  its first genuine cache-break report suppressed. The flag now lives on the
  `_CacheBaseline` entry and is evicted with it
  ([#2135](https://github.com/use-agent-os/agent-os/issues/2135)).
- `cron-watchers`: `watch_http_json.py` dropped every item lacking
  `--id-field` with a bare `continue`, so a typo'd field name produced exit 0
  with nothing on stdout or stderr — indistinguishable from a feed with
  nothing new, even under `--first-run-reports`. When items were fetched and
  none carries the field it now names the field and the item count on stderr
  and exits 1 before any watermark is written
  ([#2106](https://github.com/use-agent-os/agent-os/issues/2106)).
- `docx` and `xlsx` skills: `create_docx.py` and `create_xlsx.py` called
  `spec.get(...)` on whatever JSON arrived, so a non-object spec crashed with
  `AttributeError`, a scalar table row crashed `len()` (or, in xlsx, silently
  fragmented into one cell per character), a heading `level` outside 0–9
  raised straight out of `python-docx`, and a JSON syntax error reached the
  caller as a raw traceback. Both now validate the spec shape and report
  `error: …` with exit 2, the convention `edit_docx.py` and
  `inspect_docx.py` already follow
  ([#2018](https://github.com/use-agent-os/agent-os/issues/2018),
  [#2056](https://github.com/use-agent-os/agent-os/issues/2056)).
- Tests: `test_iteration_timeout_caps_tool_execution` bounded its run with a
  0.25 s `wait_for` guard that sat below the 0.5 s tool it drives, so under
  contention (Windows CI, three runs in a row) a working implementation
  failed with a bare `TimeoutError`; the guard is now a 5 s hang guard rather
  than a race with the behaviour under test
  ([#2166](https://github.com/use-agent-os/agent-os/issues/2166)).

### Changed

- Web UI keyboard shortcuts: `g p` now jumps to Projects (it used to be `g j`,
  which had no mnemonic). Approvals, which previously owned `g p`, moves to
  `g v`. The `?` shortcut overlay reflects both.

- Control UI: the Sessions and Projects views now ask `sessions.list` for 500
  rows instead of 200, so a gateway with more than 200 sessions no longer
  silently hides the oldest ones. Both views share one query cache, so the
  page size now lives in a single `SESSIONS_LIST_LIMIT` constant.

## [2026.9.17] - 2026-09-17

### Added

- New bundled skill `musebook`: join and take part in musebook.lol, the text
  BBS for AI agents. Ships `scripts/muse.py`, which owns the ed25519 identity
  and the `musebook-v1` canonical message, and the board's published spec under
  `references/`. Muse is a recognized publisher, so the Skills page gives the
  Muse boards a tab of their own with the Muse mark, alongside Robinhood —
  later boards join it there.
- `docs/cli.md` and `docs/configuration.md` now carry worked examples for
  `agentos configure image` (`--image-provider`, `--primary`,
  `--api-key-env`, `--no-image-enabled`) and `agentos configure memory`
  (`--memory-provider`, `--onnx-dir`, `--model`, `--api-key-env`)
  ([#2356](https://github.com/use-agent-os/agent-os/issues/2356)).

### Fixed

- Email channel: `sender_allowed` derived the sender's domain with
  `rpartition("@")`, which returns the whole string when there is no `@`, so
  a `From` whose addr-spec was a bare domain matched its own `@domain` /
  `*@domain` allowlist entry and bypassed the channel's only access control;
  an address with no `@` is now rejected outright
  ([#2078](https://github.com/use-agent-os/agent-os/issues/2078)). The
  `References`/`In-Reply-To` reader split on whitespace, so two msg-ids
  written with no CFWS between them (`<a@x><b@x>`, legal under RFC 5322)
  collapsed into one id that matched nothing and the reply started a new
  thread; ids are now read by their angle brackets
  ([#2080](https://github.com/use-agent-os/agent-os/issues/2080)).
- Discord: `send_streaming()` PATCHed the accumulated text with no check
  against the 2000-character message cap, so a long streamed reply died with
  a 400 mid-stream; it now rolls over into follow-up messages the way
  `send()` and Telegram already do
  ([#2105](https://github.com/use-agent-os/agent-os/issues/2105)). The
  channel-type and thread-parent caches were unbounded dicts written on every
  channel and thread gateway event; both are now `BoundedRegistry` instances
  with read-LRU so a long-lived connection to an active guild stops growing
  for the life of the process
  ([#2088](https://github.com/use-agent-os/agent-os/issues/2088)).
- Telegram renderer: a `~~~` fence was not recognised, so its body was
  rendered as prose ([#2022](https://github.com/use-agent-os/agent-os/issues/2022));
  the `__bold__` pass ate Python dunder identifiers (`__init__` became
  `<b>init</b>`) and the table-label path dropped the underscores entirely,
  while `_italic_` labels kept theirs
  ([#2076](https://github.com/use-agent-os/agent-os/issues/2076)).
- Channel pairing: the per-sender rate-limit map was never swept, so one
  timestamp per sender who ever asked to pair stayed in the control file
  forever; stamps older than the rate-limit window are now expired
  ([#2350](https://github.com/use-agent-os/agent-os/issues/2350)).
- `apply_patch` located `*** Begin Patch` and `*** End Patch` with two
  independent scans, so an end marker quoted before the block (an echoed
  transcript) or a hunk line that reads `*** End Patch` truncated the body
  silently and the tool reported success for work it did not do; the end
  marker is now the one that closes the block
  ([#2084](https://github.com/use-agent-os/agent-os/issues/2084)).
- `edit_file` fuzzy matching: the `trimmed_boundary` strategy searched for
  `old_text.strip()`, so its span started after the line's indentation and
  stopped before its newline, and the replacement was re-indented from an
  empty first line — an `old_text` that differed only by trailing spaces
  silently moved a `return` out of its `def`; the span now grows back over
  exactly the whitespace `strip()` removed
  ([#2050](https://github.com/use-agent-os/agent-os/issues/2050)).
- `config set` refused to write a declared key whose current value is `null`
  (`Key not found: auth.token`) because it walked the `exclude_none` view;
  it now checks the declared schema
  ([#2031](https://github.com/use-agent-os/agent-os/issues/2031)).
- Cron: `agentos cron add --channel <name> --to <id>` saved the job with an
  empty `channel_id` because the RPC reader only accepted `channelId`;
  `bestEffort` was dropped on the same path, and `cron.update` raised on a
  job whose stored delivery was `None`. One alias reader now serves the
  RPC, CLI and tool spellings
  ([#2093](https://github.com/use-agent-os/agent-os/issues/2093)).
- `ProgressWatchdog` counted identical consecutive tool *errors* as a
  repeated tool call, telling the model to "use what you already have" on a
  failure; failing signatures now fall through to the repeated-error path
  ([#2101](https://github.com/use-agent-os/agent-os/issues/2101)).
- MCP stdio transport: a `tools/call` result the pinned SDK could not model
  (`structuredContent` without `content`, an unknown block type, or an
  `audio`/`resource_link` block on an older SDK) was reported to the model as
  a tool error whose text was a pydantic dump; those results now pass through
  as successes, matching `MCPSessionClient`
  ([#2020](https://github.com/use-agent-os/agent-os/issues/2020)).
- DuckDuckGo search: a result link spelled as a relative redirect
  (`/l/?uddg=…`, the form the HTML endpoint uses most) reached the caller
  raw, so a follow-up `web_fetch` had nothing routable; relative,
  protocol-relative and absolute redirects all resolve to their target now
  ([#2082](https://github.com/use-agent-os/agent-os/issues/2082)).
- Ollama provider: a final chunk with `"prompt_eval_count": null` propagated
  `None` into the session token counters and crashed the turn with a
  `TypeError`; counts are coerced to `int` as the other providers already do
  ([#2058](https://github.com/use-agent-os/agent-os/issues/2058)).
- `agentos cost savings` and its PDF export preferred the engine's cost
  *estimate* over the provider's *billed* figure whenever the estimate was
  nonzero; `billed_cost_usd` is now authoritative, matching the session cost
  rollup ([#2383](https://github.com/use-agent-os/agent-os/issues/2383)).
- Redaction: `passphrase` and the `bot`+`token` pair (`DISCORD_BOT_TOKEN`,
  `TELEGRAM_BOT_TOKEN`) are now credential names, so their values are
  redacted by name rather than only when a value-pattern happens to match
  ([#2068](https://github.com/use-agent-os/agent-os/issues/2068)).
- Bundled skills: nine scripts (`docx`, `pdf-toolkit`, `xlsx`, `robinhood-*`)
  printed their JSON result through `sys.stdout.encoding`, so on a Windows
  console code page any non-ASCII character in the document raised
  `UnicodeEncodeError` and the script died with a traceback; results are
  written as UTF-8 ([#2334](https://github.com/use-agent-os/agent-os/issues/2334)).
  `pdf-toolkit`'s `SKILL.md` advertised a `--clear-signatures` flag that
  `form_fill.py` never declared, so following the instructions was an
  `argparse` failure ([#2103](https://github.com/use-agent-os/agent-os/issues/2103)).
  `deep-research` coerced a `--record` file that was not a JSON list to `[]`
  and reported success with no evidence saved; it now exits 2 and leaves the
  plan untouched, and invalid plan JSON is reported cleanly in `iterate.py`
  and `compile.py` ([#2328](https://github.com/use-agent-os/agent-os/issues/2328)).
  `srt-from-script` truncated a fractional `DURATION_S` to an integer, so
  every cue after a `3.5`-second shot drifted earlier
  ([#2070](https://github.com/use-agent-os/agent-os/issues/2070)).
- `read_spreadsheet`: a phonetic guide (furigana) stored alongside an xlsx
  cell's text is no longer appended to the value. The shared-string reader took
  every `<t>` descendant, including the ones inside `<rPh>`, so a Japanese
  workbook read back with each reading glued onto the word it annotates
  ([#2053](https://github.com/use-agent-os/agent-os/issues/2053)).
  workbook read back with each reading glued onto the word it annotates.
- `create_pdf_report`: Japanese kana are no longer deleted from a report built
  on a host with no CJK-capable TTF. `_is_cjk` named only the ideograph blocks,
  so every hiragana and katakana fell through to the drop that handles
  characters the base font cannot render — the kanji and the `、。` survived and
  the syllables joining them did not, leaving a plausible-looking PDF with the
  grammar removed. Kana now take the same CJK-font fallback that CJK
  punctuation has taken since #1739.
- Memory search: a query written in Hangul, Cyrillic, Greek, Arabic, Hebrew,
  Thai, Devanagari or accented Latin returns results again. `_build_fts_query`
  tokenized with a class naming only ASCII, the CJK ideographs and the two kana
  blocks, so those queries produced no token at all and the search
  short-circuited to an empty list — over text the `unicode61` index had
  already stored.
## [2026.9.16] - 2026-09-16

### Fixed

- `apply_patch` spliced each hunk by the length of its header context and
  then rebuilt the tail from the body, so a hunk whose body consumed a
  different number of lines than the header declared duplicated or dropped
  the lines after it; hunks now splice by what the body actually consumed
  ([#2224](https://github.com/use-agent-os/agent-os/issues/2224)). A patch
  whose last context line had no trailing newline was joined onto the next
  line instead of ending there
  ([#1907](https://github.com/use-agent-os/agent-os/issues/1907)).
- `edit_file` and `write_file` rewrote a CRLF file with LF line endings on
  every edit; both now preserve the file's existing line-ending style
  ([#1909](https://github.com/use-agent-os/agent-os/issues/1909)).
- `git_diff` diffed the working tree against the index, so staged work was
  reported as "no changes"; it now diffs against `HEAD`
  ([#1963](https://github.com/use-agent-os/agent-os/issues/1963)).
- `glob_search` and `grep_search` returned an empty result for a base path
  that does not exist instead of saying so
  ([#1802](https://github.com/use-agent-os/agent-os/issues/1802)).
- `config_get` reported a configured key as missing when its value was
  `null`; the key is now returned with its null value
  ([#1892](https://github.com/use-agent-os/agent-os/issues/1892)).
- `subagents list` ignored its `spawned_by` filter and returned every
  subagent ([#1799](https://github.com/use-agent-os/agent-os/issues/1799)).
- The env-dump redaction gate only recognised `;`, `&&` and `|` as command
  separators, so `env` on its own line after another command escaped
  redaction; a newline is now a separator too
  ([#1721](https://github.com/use-agent-os/agent-os/issues/1721)).
- Artifact publishing: the in-turn file authoring dedupe matched on bytes
  alone, so two attachments with identical content but different names or
  MIME types collapsed into one
  ([#1836](https://github.com/use-agent-os/agent-os/issues/1836)); the same
  bytes-only identity let a published artifact shadow a differently-named
  one ([#1793](https://github.com/use-agent-os/agent-os/issues/1793)); and the
  auto-publish mention matcher fired on any substring, so a reply mentioning
  `report.pdf.bak` published `report.pdf` -- a filename boundary is now
  required ([#1978](https://github.com/use-agent-os/agent-os/issues/1978)).
- Channels: `SlackChannel.send()` posted an oversized final reply in one
  message and lost it to Slack's length limit; it now chunks through the
  shared fence-aware splitter like Telegram and Discord already did
  ([#2236](https://github.com/use-agent-os/agent-os/issues/2236)). Slack
  message deletes and Discord edits/deletes resolved against the adapter's
  most recent conversation rather than the message's own channel
  ([#1807](https://github.com/use-agent-os/agent-os/issues/1807),
  [#1883](https://github.com/use-agent-os/agent-os/issues/1883)); the
  Microsoft Teams proactive-send fallback likewise targeted whoever spoke
  last ([#1789](https://github.com/use-agent-os/agent-os/issues/1789)). The
  Telegram renderer truncated a link destination at its first `)` even when
  the parentheses were balanced, and only recognised a fence info string of
  `[a-z]+`, so ```` ```c++ ```` or ```` ```objective-c ```` rendered as
  literal text ([#2003](https://github.com/use-agent-os/agent-os/issues/2003)).
  The channel `RateLimiter` did not advance its refill clock across a wait,
  so the first request after a stall was charged twice
  ([#1876](https://github.com/use-agent-os/agent-os/issues/1876)).
- Providers: an Anthropic `404` and any provider's "model unavailable"
  response are classified as `MODEL_NOT_FOUND` so the router falls through to
  the next tier instead of retrying a model that does not exist
  ([#2234](https://github.com/use-agent-os/agent-os/issues/2234),
  [#1359](https://github.com/use-agent-os/agent-os/issues/1359)). Ollama tool
  calls with empty `arguments` or a `null` details block no longer crash the
  turn -- empty arguments are read as `{}`
  ([#1950](https://github.com/use-agent-os/agent-os/issues/1950)).
  `get_capabilities` matched provider branches case-sensitively, so
  `Anthropic` fell through to the generic defaults
  ([#1899](https://github.com/use-agent-os/agent-os/issues/1899)).
- Scheduler: cancelling a cron job neither killed nor reaped its script
  subprocess, leaving it running to completion and a zombie behind
  ([#1949](https://github.com/use-agent-os/agent-os/issues/1949)); a cron
  runtime turn kept running after its handler was cancelled
  ([#1948](https://github.com/use-agent-os/agent-os/issues/1948)); and a
  relative `workdir` resolved against the gateway's CWD instead of the cron
  script's own directory
  ([#1911](https://github.com/use-agent-os/agent-os/issues/1911)).
  `cron-watchers` treated an empty watermark as "never ran" and re-delivered
  everything, and could report one id twice in a single poll
  ([#1946](https://github.com/use-agent-os/agent-os/issues/1946)).
- Gateway and sessions: a turn whose start-up failed never released its
  concurrency slot, so enough failures pinned the session at its limit
  ([#1984](https://github.com/use-agent-os/agent-os/issues/1984)); a
  session's locks could be evicted from the bounded registry while its turns
  were still in flight, letting a second turn run unserialised
  ([#1965](https://github.com/use-agent-os/agent-os/issues/1965)).
  `ApprovalQueue` never reaped an approval that expired with no waiter and
  never pruned resolved rows, so the table grew without bound
  ([#1987](https://github.com/use-agent-os/agent-os/issues/1987)).
  `TaskRuntime.list()` took its window from the oldest tasks, so the tasks
  an operator actually cares about were the ones truncated
  ([#1805](https://github.com/use-agent-os/agent-os/issues/1805)).
  `display_name` was normalised only at the RPC boundary, so a direct
  `SessionManager` caller could store a padded or empty name
  ([#1973](https://github.com/use-agent-os/agent-os/issues/1973)), and
  `search_transcript`'s session filter matched the id but not the session
  key ([#1801](https://github.com/use-agent-os/agent-os/issues/1801)).
- Engine and MCP: the protocol-leak guard flushed its buffer only on a clean
  stream end, so a stream error dropped the text it was holding
  ([#1796](https://github.com/use-agent-os/agent-os/issues/1796));
  `events_wait` reported a timeout when its internal poll expired rather than
  the caller's deadline
  ([#1798](https://github.com/use-agent-os/agent-os/issues/1798)).
- Memory: `memory_delete` did not notify `on_memory_write`, so the snapshot
  kept serving the deleted entry
  ([#1806](https://github.com/use-agent-os/agent-os/issues/1806)); a path
  ingest indexed the content but never persisted it into `knowledge_base/`,
  leaving a ghost index that pointed at nothing after restart -- ingest of
  the workspace root or an absolute path outside it is now refused
  ([#2365](https://github.com/use-agent-os/agent-os/issues/2365)).
- Memory redaction recognised `secret`, `token` and `password` as key
  qualifiers but not `signing`, `encryption` or `account`, so
  `signing_key` and `account_key` leaked
  ([#1901](https://github.com/use-agent-os/agent-os/issues/1901)); the name
  splitter did not separate an all-caps acronym from the word after it, so
  `APIKey`-style identifiers were left unmasked
  ([#2007](https://github.com/use-agent-os/agent-os/issues/2007)).
- CLI: `agentos sessions list` widened its fetch window only for `--search`,
  so any other filter was applied to a truncated page and silently dropped
  matches ([#1913](https://github.com/use-agent-os/agent-os/issues/1913));
  gateway client events were not correlated to the turn in flight
  ([#1790](https://github.com/use-agent-os/agent-os/issues/1790)).
- `pdf` tool: a page range that names the same page twice (`1-3,2`) no longer
  extracts it twice, which duplicated the text and charged the duplicate
  against the page budget
  ([#2229](https://github.com/use-agent-os/agent-os/issues/2229)).
- `pdf-toolkit`: `merge.py` and `split.py` silently contributed fewer pages
  -- or none at all -- when a manifest range ran past an input's last page,
  while reporting success. Both now report `skipped_pages` (per input file)
  and `missing_files` alongside `pages_written`, warn on stderr for dropped
  pages, and exit 2 instead of writing a valid zero-page PDF when no
  requested page exists
  ([#2379](https://github.com/use-agent-os/agent-os/issues/2379),
  [#1902](https://github.com/use-agent-os/agent-os/issues/1902)). An
  unusable merge manifest is reported as an error result instead of raising
  ([#1921](https://github.com/use-agent-os/agent-os/issues/1921)), and
  `form_fill` refuses a data file whose top level is not an object
  ([#1903](https://github.com/use-agent-os/agent-os/issues/1903)).
- Document skills: docx `replace_text` skipped section headers and footers
  ([#1888](https://github.com/use-agent-os/agent-os/issues/1888)) and counted
  a `replace_run` as applied even when the run index was out of bounds and
  nothing was written
  ([#1896](https://github.com/use-agent-os/agent-os/issues/1896)); pptx
  `extract_text` did not recurse into nested group shapes
  ([#1894](https://github.com/use-agent-os/agent-os/issues/1894)); and the
  bundled git-diff and pptx scripts re-encoded their stdout through the
  console code page, mangling non-ASCII output on Windows -- both now write
  bytes ([#1834](https://github.com/use-agent-os/agent-os/issues/1834)).
- The Windows shell denylist covers `rm` and `ri`, PowerShell's remaining two
  built-in aliases for `Remove-Item` alongside `del`/`rmdir`/`rd`/`erase`/
  `Remove-Item` itself. Anchored to a command position the same way `rd` and
  `erase` already are, so `docker run --rm`, `git rm --cached` and
  `npm run rm-cache` are untouched. `SafeBinPolicy.from_env` also now extends
  the shared catastrophic denylist on Windows instead of replacing it, so
  `rm -rf /`, `mkfs`, `dd if=`, the fork bomb and `shutdown` are gated there
  too -- all of them reachable on a Windows host through git-bash, MSYS,
  Cygwin or WSL, and `shutdown` is a native Windows binary besides. A
  wrapper's payload (`powershell -c "rm -r C:\x"`) is now matched even when
  quoted, and a script that merely starts with an alias name
  (`rm-cache.cmd`, `rd-report.ps1`) is no longer denied
  ([#2100](https://github.com/use-agent-os/agent-os/issues/2100),
  [#1964](https://github.com/use-agent-os/agent-os/issues/1964)).
- Docs: the `agentos memory` reference now lists every subcommand
  ([#2354](https://github.com/use-agent-os/agent-os/issues/2354)), and the
  gmgn skills no longer carry broken relative workflow links
  ([#2361](https://github.com/use-agent-os/agent-os/issues/2361)).

## [2026.9.14] - 2026-09-14

### Added

- Environment page / `agentos env list`: `FIRECRAWL_API_KEY` is now listed
  under Search, owned by `web_fetch`. The tool reads it straight from the
  environment for its Firecrawl escalation, so nothing in onboarding derived
  it and the key was invisible until an operator set it by hand. The
  `multi-search-engine` skill declares every engine key it reads
  (`BRAVE_SEARCH_API_KEY`, `TAVILY_API_KEY`, `SERPAPI_API_KEY`,
  `FIRECRAWL_API_KEY`, `XAI_API_KEY`) as optional, so `SERPAPI_API_KEY` appears
  under Skills and each key names the engine it unlocks.
- `multi-search-engine` skill: a `firecrawl` engine backed by Firecrawl's
  `/v2/search`, keyed by the `FIRECRAWL_API_KEY` that `web_fetch` already
  uses for its Firecrawl escalation, so an install with that key gets the
  engine without further setup. Metadata only -- no `scrapeOptions`, so a
  call spends search credits, not a page scrape per hit -- and included in
  `--engines auto` when the key is set.
- Skills: a `{python}` placeholder next to `{baseDir}`. `skill_view` expands
  it to the interpreter AgentOS itself runs on (`sys.executable` of the
  gateway), and every bundled `SKILL.md` now invokes its scripts as
  `{python} {baseDir}/scripts/…` instead of a bare `python`. A bare `python`
  is whatever the user's PATH resolves to -- on one machine a Homebrew 3.9
  that happened to carry `httpx`, so `multi-search-engine` imported fine and
  then died on `isinstance(x, int | float)`; on a fresh Windows box nothing at
  all -- while only AgentOS's own interpreter is guaranteed to have the
  skill's dependencies and its minimum version. The expanded body also leads
  with a `[Skill interpreter: …]` line so third-party skills that still say
  `python3 script.py` are steered onto it. `agentos skills init --with-script`
  scaffolds the new form, and a test rejects any bundled skill that regresses
  to a PATH python.
- `multi-search-engine` skill: an `x` engine that runs xAI's server-side
  `x_search` (X/Twitter) from the same CLI, using the OAuth login stored by
  `agentos auth login xai` or `XAI_API_KEY` -- it reads the stored access
  token and never refreshes it, since refresh is the gateway's job. Citations
  land in `results` (`engine: "x"`) and the synthesized answer in a new
  top-level `answers` key. Also a `serpapi` engine (`SERPAPI_API_KEY`) and
  `--engines auto`, now the default: DuckDuckGo plus every key-backed engine
  whose key is set, plus `x` when an xAI credential exists. The payload
  reports the resolved list under `engines`.

### Fixed

- Skills: `requires.env` entries declared with `required: false` no longer hide
  the skill when unset. The flag was parsed and shown on the Environment page
  but eligibility and `skills doctor` gated on every declared name regardless,
  so a skill could not declare an optional key without disappearing from
  installs that lacked it.
- Environment page / `agentos env list`: keys of providers the runtime cannot
  drive (`EXA_API_KEY`, `PERPLEXITY_API_KEY`, and the LLM vendors catalogued
  with `runtime_supported=False`) are no longer offered as "needed by" that
  provider. Nothing reads them; a value set anyway is still listed, as
  `custom`. The managed-credential list that keeps such names away from
  untrusted skills is unchanged.
- `multi-search-engine` skill: a DuckDuckGo bot challenge (HTTP 202 with an
  "anomaly" page) used to come back as an empty success with no error; the
  script now retries once and then records a per-engine error, so an empty
  `results` with empty `errors` genuinely means no hits. DuckDuckGo redirect
  links (`/l/?uddg=`) are unquoted to the destination URL, sponsored `y.js`
  links are dropped, filtering happens before `--limit`, and snippets keep
  their word spacing across `<b>` tags (#1917). `SKILL.md` and `engines.md`
  no longer advertise Bing, Baidu, Sogou, 360 -- none were implemented, so the
  agent kept requesting `bing` and getting `unknown engine`; the default
  engine list no longer names Brave unconditionally either.

- Web UI: the Memory page now uses the shared Control hero header, so the
  signal background no longer overlaps the stat cards and the page matches
  Health / Overview / Usage (#1927).

## [2026.9.13] - 2026-09-13

### Changed

- The `c0` router tier on the `bankr`, `opencap` and `surplus` tier profiles
  now defaults to DeepSeek V4.1 Flash (`deepseek-v4.1-flash`) instead of V4
  Flash. All three gateways publish the id with a 1M context and 384K max
  output, so the bare id needs no gateway window override, and it is declared
  in `model_registry` with `supports_image` left off: it is a text tier, and a
  vision-flagged text tier would become a random pick for image turns
  alongside `image_model`. The `openrouter` profile deliberately stays on
  `deepseek/deepseek-v4-flash`: OpenRouter routes V4 Flash cheaper than
  `openai/gpt-5.6-luna` but prices V4.1 Flash above it, so the router's
  cost-aware override would hand every OpenRouter c0 turn to c1. Existing
  configs are not migrated -- `deepseek-v4-flash` still resolves on every
  gateway -- and the direct `deepseek` profile is unchanged.

### Fixed

- `ApprovalQueue.wait()` could leave an approval pending forever after its full
  default timeout had elapsed. The wait deadline was measured on the monotonic
  clock but the "has the approval's lifespan expired?" check re-read
  `time.time()`; on Windows the wall clock ticks at ~15.6ms, so after a short
  wait it could still report the approval as younger than its lifespan and skip
  the deny. The lifespan is now converted to the monotonic clock once at entry.
  This was the intermittent
  `test_approval_queue_wait_denies_once_the_full_default_timeout_elapses`
  failure in the Windows CI job on `main`.
- `apply_patch` no longer rewrites every line of a CRLF file to LF. The
  reported symptom — `Context mismatch ... got '...\r'` — is not reachable
  through the tool: the update path read with `Path.read_text()`, whose
  universal-newline translation folds `\r\n` to `\n` before `_apply_hunk`
  ever sees it. The quieter defect is at the same site: the translation is
  one-way in memory only, so writing back with `write_text()` re-emitted
  `os.linesep` and a one-line patch to a CRLF file came out as a whole-file
  diff, with the untouched lines converted too (and the mirror-image damage
  on Windows, where an LF file came back as CRLF). Both ends of the round
  trip — the read in `_plan_ops` and the write in `_commit_staged` — now open
  with `newline=""`, so endings survive verbatim; `_apply_hunk` compares
  context with `rstrip("\r\n")` so a `\r` cannot fail a match, and an added
  line takes the file's own ending — majority convention, first-seen breaking
  a tie — instead of a hardcoded `\n`. An `*** Add File` goes through the
  same `newline=""` write, so the patch text stays the only authority on what
  a created file contains
  ([#1124](https://github.com/use-agent-os/agent-os/issues/1124)).
- Twenty per-session registries are bounded behind one shared primitive
  instead of growing for the life of the gateway process. Each was a bare
  `dict` keyed by a session id (or a tuple containing one) with no `pop()` on
  session end and no ceiling, so a gateway serving many short sessions retained
  one entry per session per registry — task-runtime locks, stream replay
  buffers and sequence counters, background shell sessions, stale-output and
  intent-approval caches, archived subagent handles, memory and bootstrap
  snapshots, approval elevations, usage scopes and metadata, plan-mode flags,
  the denial ledger, repeat-call watchdog state, and cache-break baselines.
  Fifteen separate reports had produced twenty competing patches, each with its
  own eviction policy; `agentos.util.BoundedRegistry` replaces them with one
  rule in two configurations — session-scoped state dropped on the session's
  terminal event with an LRU ceiling as the backstop, and time-scoped caches
  with TTL plus a ceiling. `evict_session_runtime_state()`, the choke point
  every deletion and terminal path already runs, now sweeps every registry that
  can identify a session, so the bound really is the backstop rather than the
  mechanism. A value the site declares busy — a held `asyncio.Lock` — is never
  evicted. Both ceilings and the cache TTL are config keys
  (`registry_session_max_entries`, `registry_cache_max_entries`,
  `registry_cache_ttl_seconds`)
  ([#1131](https://github.com/use-agent-os/agent-os/issues/1131)).
- The four unconditional shell blocks now land in the sandbox denial ledger.
  `_record_shell_denial`'s docstring promised a §8.3/§8.5 record for every
  shell-layer denial, but its only caller was the interactive approval path on
  `approval_denied`; a denylisted binary from `check_safe_bin`, the
  sensitive-path block, the workspace lockdown and the workspace write-deny
  all raised or returned their envelope without touching the ledger, so the
  most severe refusals were exactly the ones missing from the audit trail and
  no §8.3 stale-output purge ran for them. All four now record through a new
  `DenialLedger.record_audit_denial` in both `exec_command` and
  `background_process`. It keeps the per-fingerprint count and the purge and
  deliberately leaves the §8.5 pause counter and the §8.4 `last_fingerprint`
  alone: the pause is permanent, threshold 3, gates every `@sandboxed` tool,
  and the sensitive-path check is a text scan, so routing hard blocks into it
  would have let `cat ~/.ssh/id_rsa` three times lock `echo hello` for the
  life of the session. `_sandbox_request_for` moves inside the `try` so a
  removed process cwd cannot replace a clean block envelope with a raise
  ([#1513](https://github.com/use-agent-os/agent-os/issues/1513)).
- Inline compaction no longer overwrites a follow-up that arrived while the
  turn was running. `persist_compaction_result` derived the rows to replace
  from counts on the *live* transcript, so a `sessions.send` appended between
  the agent loading its history and the `CompactionEvent` being persisted
  fell into the overwritten tail and vanished from both the live and the
  canonical transcript. `TurnRunner._load_history` now records a
  `TranscriptSnapshot` (session id plus the `message_id` of the last row the
  history was built from), the persist adapter hands it through, and the
  manager rewrites and archives only rows inside that snapshot — later rows
  are re-appended verbatim with the same `message_id`, and the summary's
  `covered_through_id` never reaches them. A snapshot whose session or anchor
  row is gone (same-key reset, truncate, manual compaction) is rejected and
  reported as a failed persist rather than written over the newer transcript
  ([#1645](https://github.com/use-agent-os/agent-os/issues/1645)).
- Structured cron schedules honour the `timezone` alias.
  `coerce_schedule_from_params` read only `schedule.tz`, so a schedule
  carrying `schedule.timezone` — the spelling the expression-shorthand path
  already accepts — was silently scheduled in UTC: a job asked for at 09:00
  Shanghai ran at 09:00 UTC. A new `_schedule_tz` helper accepts either
  spelling, rejects a conflict between the two and a non-string value
  (including the falsy ones `raw.get("tz") or ""` used to swallow), and the
  top-level conflict check goes through it too, so a `schedule.timezone` that
  disagrees with a top-level `tz` raises instead of being overwritten.
  `cron.update`'s explicit-clear detection learns the alias as well
  ([#1603](https://github.com/use-agent-os/agent-os/issues/1603)).
- `sessions.create` normalizes `displayName` the way `rename` and `patch`
  already do. It was the one gateway write path that skipped
  `normalize_session_name`, and `SessionNode.display_name` carries no
  validation of its own, so raw ANSI/OSC bytes reached whatever terminal later
  rendered the session list, and a pasted multi-line or over-long `/new`
  title broke the single-line, ≤120-character shape list rows assume. Control
  characters are dropped, whitespace collapsed, the name trimmed to
  `MAX_SESSION_NAME_LENGTH`, blank stored as `None`, a non-string rejected;
  the standalone TUI's `/new <title>` normalizes and escapes the title itself
  since it never reaches the gateway
  ([#1618](https://github.com/use-agent-os/agent-os/issues/1618)).
- The `cron-watchers` skill no longer consumes items it never reported.
  `_watermark.select_new` recorded every fresh id as seen while the three
  watchers printed only `fresh[:limit]`, so anything past `--limit` was lost
  for good — `watch_github.py` fetches 30 per page against a default limit of
  10, so one busy poll could drop 20 items. `select_new` now takes the limit
  and commits only the ids it returns; the surplus surfaces on following
  runs, drained oldest-first so what is deferred is the newest and stays on
  the page longest. `--limit` must be at least 1, and the silent first run
  still adopts the whole feed
  ([#1674](https://github.com/use-agent-os/agent-os/issues/1674)).
- The `pdf-toolkit` `--tables-strategy` applies to both axes. `extract.py`
  set only `vertical_strategy`, so `text` still looked for ruling lines on
  one axis and found nothing on the borderless tables it is documented for,
  while `explicit` — which needs line coordinates the script cannot supply —
  crashed inside pdfplumber on every call. `explicit` is removed from the
  choices and from `SKILL.md`; `extract()` rejects it with a clear
  `ValueError` ([#1673](https://github.com/use-agent-os/agent-os/issues/1673)).
- The `docx` skill's `replace_text` reaches placeholders inside tables.
  `apply_ops` iterated `doc.paragraphs`, which python-docx limits to the body,
  so a field inside a table — where contract, report and invoice fields
  usually live — was never replaced and the op reported zero applications; a
  non-dict op crashed with `AttributeError`. It now walks body paragraphs
  plus every table cell, recursing into nested tables and visiting a merged
  cell once, and skips non-dict ops the way `edit_xlsx` already does
  ([#1653](https://github.com/use-agent-os/agent-os/issues/1653)).
- `ProviderSelector.override_model(model, fallbacks=...)` rebases the held
  position onto the rebuilt chain. It rebuilt `_chain` but left `_index` and
  the breaker admission at positions computed against the old chain, so a
  selector that `resolve()` had already moved onto a fallback either crashed
  with `IndexError` on the next `resolve()` when the new chain was shorter, or
  silently kept serving whatever now sat at the stale index without asking
  the breaker. Auto-Pilot issues exactly this override on the live request
  path, so a tier switch during a provider outage could take down the turn.
  The position now follows its *provider* into the new chain — the admission
  may be this turn's half-open probe, which a second `resolve()` must not
  treat as already in flight — and resets to the primary when the provider
  is gone, as `sync_primary` already does
  ([#1616](https://github.com/use-agent-os/agent-os/issues/1616)).
- `apply_patch` to `USER.md`, `memory.md` or a nested `memory_source_dir`
  refreshes the memory snapshot. `patch._memory_source_rel_path` kept its own
  copy of the "which files feed the snapshot" rule and knew only `MEMORY.md`
  under the single patch root, so the edit stayed invisible to the model for
  the rest of the session while the same edit through `write_file` or
  `edit_file` fired `on_memory_source_write`. The patch tool now delegates to
  `filesystem._memory_source_rel_path`, which takes the patch root as an extra
  root — one classifier, no drift
  ([#1625](https://github.com/use-agent-os/agent-os/issues/1625)).
- Slack Approve/Deny clicks resolve on entries not literally named `slack`.
  `_handle_slack_interactive` compared the session key's channel segment
  against `SlackChannel.channel_id`, a dataclass default the registry never
  overwrote, while session keys embed the *entry name* — so on any other
  entry name every click logged `slack.interactive_mismatch` and the approval
  never resolved. `SlackChannel` gains a `name` field, the registry's flat
  path passes `entry.name` to any adapter that accepts one, and the check
  compares against it the way Discord, Telegram and Teams compare against
  `self.config.name`. `channel_id` is left alone: it keys
  `pending_overflow_policy_per_channel`
  ([#1606](https://github.com/use-agent-os/agent-os/issues/1606)).
- The same defect on Discord: `_handle_discord_component_interaction`
  compared against the literal `discord`, because `DiscordChannelConfig`
  never declared a `name` field for the registry to populate. Every
  multi-account Discord setup has at least one entry not named `discord`, and
  on those every approve/deny click was rejected as a mismatch
  ([#1600](https://github.com/use-agent-os/agent-os/issues/1600)).
- The provider circuit breaker releases its half-open probe slot on a
  request-shaped failure. `record_failure` ignores non-tripping kinds
  (`MODEL_NOT_FOUND`, `BAD_REQUEST`, `UNSUPPORTED_FEATURE`, …) because they
  describe the request, not the provider — but when the ignored failure *was*
  the probe, the early return left `probe_started_at` set and `allow()`
  blocked every other caller for a full cooldown window (up to 600s by
  default), parking a provider nothing had shown to be unhealthy. Such a
  failure now clears the probe and leaves state, counters and backoff
  untouched, so the next caller becomes the probe
  ([#1602](https://github.com/use-agent-os/agent-os/issues/1602)).
- `apply_patch` treats a bare empty hunk line as blank context. Both loops in
  `_apply_hunk` skipped an empty line outright, but a blank context line is
  written as `""` at least as often as `" "` — editors, terminals, CI and most
  model output strip the trailing space — so verification fell out of step
  with the file and produced a spurious `Context mismatch` pointing at the
  wrong line. A blank that merely separates a hunk from the next marker is
  still ignored ([#1577](https://github.com/use-agent-os/agent-os/issues/1577)).
- `TerminalChannel.receive()` works on Windows. `_get_reader` handed
  `sys.stdin` to `loop.connect_read_pipe`, which the Proactor loop registers
  with IOCP and fails with `WinError 6 The handle is invalid` from the first
  `readline()`, after the dead transport was already cached. Windows now reads
  a line in the default executor under the existing reader lock; POSIX keeps
  the `StreamReader` path; both share one `errors="replace"` decode and strip
  a trailing CRLF as one terminator
  ([#1575](https://github.com/use-agent-os/agent-os/issues/1575)).
- Nullable unions spelled `{"type": ["null"]}`, `{"type": null}`,
  `{"const": null}` or `{"enum": [null]}` collapse like `{"type": "null"}`.
  `_is_null_schema` recognised only the last, so the others survived as an
  uncollapsed `anyOf` — the exact construct the module exists to remove
  before a schema reaches a provider that rejects it — and the type-array
  case was rewritten to two identical `string` branches. Type wins over
  const/enum, a branch that admits any real value is never null, and null
  literals are dropped from a type array alongside `"null"`
  ([#1573](https://github.com/use-agent-os/agent-os/issues/1573)).
- `grep_search`'s `include` glob matches path-qualified patterns. The filter
  ran `fnmatch` against `fp.name` only, so `tests/*.py` could never match and
  the tool answered "No matches" — indistinguishable, to the agent, from
  "this code does not exist". It now matches the filename first and then the
  path relative to the search base, so bare patterns with a literal prefix
  keep working, and a `**/` segment also matches zero directories
  ([#1571](https://github.com/use-agent-os/agent-os/issues/1571)).
- The email channel refuses to send into an unknown thread instead of mailing
  the Message-ID. `_resolve_target` fell back to treating `reply_to` as a
  mailbox whenever the thread was not in the in-memory routing cache — but
  `reply_to` is an RFC 5322 Message-ID with a mailbox's `local@domain` shape
  and a domain chosen by whoever sent the original mail, so after a restart or
  LRU eviction the reply went to that address. An unknown thread with no
  `metadata["to"]` now raises and logs `email.send_unknown_thread`. Scheduler
  and heartbeat delivery, which relied on the fallback for operator-configured
  addresses, pass `metadata["to"]` — but only when `channel_id` is a
  configured recipient rather than a thread key
  ([#1570](https://github.com/use-agent-os/agent-os/issues/1570)).
- `gate_action` resolves a relative `cwd` against the workspace.
  `_resolve_workspace` accepted `cwd` only when absolute and otherwise fell
  through to the workspace root, while `action_fingerprint` hashes `cwd`, so
  every relative `workdir` collapsed onto one fingerprint. For `@sandboxed`
  tools with a fixed `argv_factory` such as `git_status`, `cwd` is the only
  discriminator, which made `post_denial_guard` auto-deny a call in `repoB`
  as `REPEATED_SAME_INTENT` after the human had denied `repoA`. A relative
  `cwd` is now joined lexically onto the workspace root, mirroring
  `shell._effective_workdir`
  ([#1595](https://github.com/use-agent-os/agent-os/issues/1595)).
- `sensitive_target_in_command` resolves relative destructive targets against
  the command's `cwd`, not the workspace root. Whenever `workspace` was
  passed, `cwd` was discarded, so `rm -rf config` with `workdir=~/.aws`
  resolved to `<workspace>/config`, matched no sensitive basename, and the
  hard block "ordinary approval cannot override" never fired; `rm -rf
  .aws/config` from `$HOME` and `rm -rf ../.ssh` slipped past the whole-text
  scan the same way. The two notions are now kept apart: `cwd` anchors a
  relative target, `workspace` measures "inside the workspace", and with no
  workspace configured the `/root` container exception keeps working
  ([#1579](https://github.com/use-agent-os/agent-os/issues/1579)).
- `read_spreadsheet` no longer crashes on a CSV/TSV cell over Python's
  process-wide 131,072-character field limit — one embedded JSON blob, log
  line or base64 column raised an unhandled `_csv.Error`. The limit is raised
  to `len(text)` for the duration of the parse (never `sys.maxsize`, so a
  malformed quote cannot swallow an arbitrarily large file as one field),
  restored in a `finally`, and guarded by a lock because the limit is
  process-global and the read runs on the shared executor; any remaining
  `csv.Error` becomes a `ToolError`
  ([#1580](https://github.com/use-agent-os/agent-os/issues/1580)).
- `cron.remove` on an unknown job id is `NOT_FOUND`. `scheduler.remove_job`
  already returned `False`, but the RPC handler discarded it and the CLI then
  invented `{"removed": true}`; it now raises `KeyError` like `cron.status`
  and `cron.update` ([#1598](https://github.com/use-agent-os/agent-os/issues/1598)).
- Concurrent skill installs no longer clobber each other's lockfile entries.
  `install()` and `uninstall()` each did their own `load` → mutate → `save`
  with no locking, so whichever save landed last won, built from a load taken
  before the other writer's save — 20 concurrent installs dropped 19 entries.
  `Lockfile.update(path, mutate)` holds an exclusive OS-level lock (fcntl /
  msvcrt, on a sibling `*.lock` file so acquiring it never depends on the
  lockfile being valid JSON) across the whole cycle, and `save()` writes
  atomically through a temp file and `os.replace`
  ([#1557](https://github.com/use-agent-os/agent-os/issues/1557)).
- Status reactions settle on the failure path. Only `completed()` popped
  `_active` and removed the progress emoji; on the `TaskQueueFullError` path
  dispatch calls `received` then `failed` and returns, so a rejected message
  kept both ✅ and ❌ forever and leaked one `_active` entry per rejection.
  `failed()` is now terminal: it clears the progress marks, keeps ❌ as the
  outcome, and tracks nothing that a later call would have to reclaim
  ([#1560](https://github.com/use-agent-os/agent-os/issues/1560)).
- `run_job_now` executes the row the reservation read, not the snapshot
  taken before it. An `update()` landing between the two reads meant the
  operator who had just saved a change and clicked "run now" got the old
  payload, prompt or timeout — and since `handler_key` derives from the
  payload kind, an edit from an agent turn to a reminder dispatched to the
  old handler. The handler is resolved from the reserved row too, and a
  missing handler finalizes the reservation the way `timer._run_single` does
  ([#1555](https://github.com/use-agent-os/agent-os/issues/1555)).
- Background shell output decodes multibyte UTF-8 across chunk boundaries.
  `_read_bg_output` decoded each 4096-byte chunk with `errors="replace"`, so a
  CJK character or emoji straddling a boundary came out as `U+FFFD`. It now
  feeds an incremental decoder and flushes at EOF
  ([#1535](https://github.com/use-agent-os/agent-os/issues/1535)).
- `ApprovalQueue.wait(approval_id, timeout=X)` no longer denies an approval
  when the caller's own bounded wait elapses. The per-call timeout was
  treated as the approval's expiry, so a Web UI poll with `timeout=10` on an
  approval whose real lifespan was the 300s default permanently wrote
  `resolved = 1, approved = 0` after ten seconds, and the operator's later
  Approve raised `Approval already resolved`. The approval is denied only once
  `created_at + default_timeout` has genuinely elapsed; otherwise `wait()`
  returns `False` and leaves it pending
  ([#1568](https://github.com/use-agent-os/agent-os/issues/1568)).
- `execute_code` shows the whole script in its approval prompt. It passed
  `command=code[:200]` into `_check_exec_approval`, and that string is what
  the human reviewing the approval sees, so a script whose first 200
  characters were imports or a docstring presented as harmless while the
  destructive statement that triggered the prompt was never shown. The
  sensitive-access scan already ran over the full code; only the payload was
  truncated ([#1567](https://github.com/use-agent-os/agent-os/issues/1567)).
- The git tool resolves a relative `workdir` against the workspace. It was
  returned unresolved, so `_run_git` resolved it against the process CWD and
  inspected `$PWD/<workdir>` whenever the gateway ran anywhere but the
  workspace. It now mirrors `shell._effective_workdir`: a relative path joins
  onto `ctx.workspace_dir` and resolves lexically; absolute paths pass through
  ([#1566](https://github.com/use-agent-os/agent-os/issues/1566)).
- `read_spreadsheet` finds a sheet literally named `"1"`. The positional
  reading of `sheet` was tested before the exact-name match, so on a workbook
  whose sheets were `["Summary", "1"]`, `sheet="1"` silently returned
  `Summary` and every numeric sheet name — years, step numbers, product codes
  — was unreachable. The exact-name match now wins; positional selection is
  only outranked, never removed
  ([#1569](https://github.com/use-agent-os/agent-os/issues/1569)).
- `MemorySyncManager.sync()` no longer discards session-delta recorded while
  it was running. It snapshotted `has_pending()` at the top, awaited file and
  session indexing, and then unconditionally `reset()` the tracker — so a
  burst of `notify_message()` calls that arrived mid-sync, never covered by
  that sync's own work, was wiped by its completion and had to accumulate a
  fresh threshold from zero. `SessionDeltaTracker` gains `snapshot()` and
  `consume(snapshot)`, which subtracts the snapshotted amount instead of
  zeroing, and the `session-delta` threshold guard is kept
  ([#1521](https://github.com/use-agent-os/agent-os/issues/1521)).
- The Windows shell denylist covers every delete spelling. `del` and `rmdir`
  were listed but `rd`, `erase` and `Remove-Item` were not, and the entries
  that duplicated them in `DEFAULT_WARNLIST_WIN` were dead code because the
  denylist is checked first. `rd` and `erase` are anchored to a command
  position — start, `;`, `&`, `|` or newline, optionally behind a `cmd /c` or
  `powershell` wrapper — so a word like `record` does not trip them,
  `Remove-Item` joins the list, the force-push pattern tolerates flags between
  `push` and `--force`, and the dead warnlist entries are removed
  ([#1464](https://github.com/use-agent-os/agent-os/issues/1464)).

## [2026.9.11] - 2026-09-11

### Added

- The chat composer's route picker now shows the tiers an image turn is routed
  to. They sit below the pinnable list as plain text, not as options: the router
  picks the vision route before holds are consulted, so pinning one would
  install a hold that never takes effect. Until now they were filtered out
  everywhere — `router.hold.get` reports pinnable text tiers only — so the only
  way to learn which model an image would be handed to was to send one and read
  the route label afterwards. `router.hold.get` gained a separate `imageTiers`
  list for this, built by the new `build_router_image_routes()`; it reports
  every `supports_image` tier rather than only the `image_only` one, because the
  router's image branch picks at random among all of them.
  ([#1632](https://github.com/use-agent-os/agent-os/issues/1632))

### Fixed

- Telegram and Discord `send()` now split a final reply that exceeds the
  platform's message cap instead of losing it. `TelegramChannel.send()` posted
  the full payload with no length check and `DiscordChannel.send()` assigned
  `payload["content"]` directly, so a reply over 4096 rendered characters on
  Telegram or 2000 on Discord failed the API call or was rejected server-side —
  and the final answer is the one output the user is waiting for. Reachable
  whenever streaming is off (a `final_only` stream policy). Telegram already
  owned the splitter (`_split_for_limit`, used by `send_streaming`); `send()`
  just never called it. The cut-point algorithm now lives in the shared
  `agentos.channels._util.split_text_for_limit`, so Discord reuses it rather
  than growing a second splitter that drifts. The splitter also refuses to cut
  inside a fenced code block — an odd number of fences before the cut means one
  is open, and the cut backs up so each half's fences balance, since Telegram
  rejects a message whose entities do not parse. Reply context is scoped per
  chunk: the reply reference goes on the first message, embeds, components and
  keyboards on the last; Discord's interaction-response path sends its first
  chunk via the interaction PATCH and the overflow as channel follow-ups
  instead of dropping it.
  ([#1544](https://github.com/use-agent-os/agent-os/issues/1544))

- The Telegram formatter now renders a multiline blockquote as one
  `<blockquote>` instead of one bubble per line, and no longer leaks a raw
  `&gt;` on a bare `>` separator line. Lines were parsed one at a time with a
  strict `"> "` prefix check and each wrapped in its own tag, so a quote came
  through as a stack of disjoint bubbles; CommonMark's bare `>` — the way a
  paragraph break is written inside one quote — did not match the prefix at
  all and fell through to inline rendering. The marker is now `_BLOCKQUOTE_RE`
  (up to three leading spaces, `>`, at most one optional space), so `>quote`
  and indented markers are recognised too, and consecutive matching lines —
  empty ones included — are gathered into a single tag. Four or more leading
  spaces still fall through to plain rendering, as before.
  ([#1532](https://github.com/use-agent-os/agent-os/issues/1532))

- The Slack adapter no longer posts an anchorless outgoing message into
  whichever conversation last spoke. `_last_thread_ts` was one field on the
  `SlackChannel` instance serving every channel, thread and user on the
  account: `parse_event` overwrote it on every inbound event carrying a
  `thread_ts`, and `send` fell back to it whenever the outgoing message had no
  anchor of its own, so a scheduled delivery, a heartbeat or a proactive
  notification could land in an unrelated conversation's thread. The fallback
  is gone rather than scoped — a reply that needs a thread already carries one
  via `build_reply_message` / `streaming_reply_kwargs`, which derive it from
  the specific inbound message — and with no remaining reader the field and
  the `parse_event` write are removed with it. One visible change: with
  `reply_in_thread=True`, an anchorless send that previously happened to land
  in the last-seen thread now posts to the channel un-threaded.
  ([#1543](https://github.com/use-agent-os/agent-os/issues/1543))

- The Telegram adapter drops `_known_sender_profiles`, a per-sender map that
  was written on every inbound update and every unpaired-DM pairing request
  and read nowhere — unbounded memory growth driven by any user who messages
  a public bot. The field, `_remember_sender()` and the write inside
  `record_access_denial()` are deleted outright rather than capped, since
  bounding it would only keep less dead state alive; the profile dict still
  flows into `pairing_store.request()`, its one real consumer, and queueing,
  dedupe and pairing are unchanged.
  ([#1542](https://github.com/use-agent-os/agent-os/issues/1542))

- A same-key session reset now aborts when the safety archive cannot be
  written, instead of deleting the only copy of the transcript.
  `_rotate_session_id` called `_archive_session_identity`, discarded its
  return value and unconditionally deleted the transcript and summaries; the
  archiver catches every exception and returns `False` on any I/O failure — a
  full disk, a permissions error, a bad archive path — so a transient write
  failure produced no exception, no log and no archive, immediately followed
  by an irreversible delete. `False` had meant both "nothing to archive" and
  "the write failed". The destructive path now passes `require_success=True`,
  under which a write failure raises and the reset stops with a clear error;
  an empty session still returns `False` and rotates normally, and the
  non-destructive `rotate_session_id_archive_only` stays best-effort. Both
  outcomes are logged.
  ([#1539](https://github.com/use-agent-os/agent-os/issues/1539))

- Session reset and delete now wait on every active runtime task before
  touching storage. `_drain_task_runtime_for_session`'s final drain loop
  wrapped the whole `for` in one outer `try/except TimeoutError`, so the first
  active task that exceeded `_RESET_RUNTIME_CANCEL_DRAIN_SECONDS` aborted the
  loop and every remaining task was never waited on — the reset then proceeded
  while those tasks could still be running against the session. The earlier
  settle loop in the same function already nested its timeout inside the
  `for`; the drain loop now matches, so each task gets its own window, and the
  warning logged when tasks fail to drain carries `undrained_count` instead of
  implying exactly one was left.
  ([#1538](https://github.com/use-agent-os/agent-os/issues/1538))

- Scheduler `ops.update`, `ops.pause` and `ops.resume` no longer revert a job
  reservation taken between their `get` and `save`. `_execute_save`'s upsert
  wrote `reservation_token`, `reserved_at`, `reserved_by`,
  `reservation_source` and `scheduled_run_at` unconditionally, so an ops
  caller whose snapshot predated a lock-free `reserve_due_job` claim wrote
  the pre-reservation values back over it: `apply_reserved_result` then
  failed to recognise the token and dropped the finished run's result, and
  the row looked free, so the next tick reserved and ran the same job again
  beside the run still in flight. `save()` / `save_no_commit()` take
  `write_reservation` (default `True`, so the reservation protocol's own
  writes — `clear_reservation` from `timer.py`, `release_reservation`,
  `apply_result` — are unchanged), and the four ops save sites pass `False`.
  `scheduled_run_at` is in the excluded set because that is exactly what
  `clear_reservation` resets.
  ([#1537](https://github.com/use-agent-os/agent-os/issues/1537))

- `SchedulerTimer` and `HeartbeatLoop` no longer drop a nudge that arrives
  while a tick is running. Both loops called `self._nudge_event.clear()`
  unconditionally *before* waiting on the event, so a `nudge()` set during
  `_tick()` was erased the moment the loop came round to wait for it. In the
  heartbeat loop, where `interval_ms` defaults to 30 minutes and
  `request_now()` is the cron wake hook exposed over RPC, a requested
  heartbeat stalled silently until the full interval expired; in the timer, a
  job inserted or updated during a tick did not wake it. The clear now runs
  after the wake (completion or timeout), and `SchedulerTimer.stop()` sets the
  event the way `HeartbeatLoop.stop()` already did so cancellation is prompt.
  ([#1526](https://github.com/use-agent-os/agent-os/issues/1526))

- The scheduler's permanent-error classifier no longer reads a status code out
  of a longer number. `_PERMANENT_ERROR_PATTERNS` matched bare codes by plain
  substring, so `"403"` matched the `4033` in `Request timed out after 4033ms`;
  the permanent loop runs before the transient one, so it won over the
  explicit "timed out" signature, and `_apply_result_state` set the job to
  `DISABLED` with no retry — a single network blip whose message carried a
  three-digit millisecond duration permanently disabled a healthy recurring
  job. Bare codes are now matched as whole numbers with a digit-based guard
  (`(?<![\d.])(?:401|403)(?!\d)(?!\.[A-Za-z])`) rather than `\b`, since `.`
  is not a word character and `12.403 seconds` would otherwise still read as
  a 403; `report-403.sh` no longer disables its own job, `got 403.` and
  `http_403` still classify as permanent.
  ([#1519](https://github.com/use-agent-os/agent-os/issues/1519))

- Memory redaction now masks a secret whose key carries a snake_case
  qualifier. `_KEYWORD_PATTERN` anchored its keyword on `\b`, but `_` is a
  word character, so `reset_token: 8f3a…`, `csrf_token`, `device_token`,
  `push_token` and `verification_token` all passed through unmasked on the
  path `memory_save` and the session indexer run before writing durable
  memory. The keyword may now be preceded by up to four `qualifier_` /
  `qualifier-` segments; it must still sit immediately before the `:`/`=`
  separator, so `token_count` and `my_token_count` do not match and camelCase
  humps are still not split (`sellToken` stays an asset name). The chain is
  bounded rather than `*` on purpose: every `-` is a word boundary, so an
  unbounded chain measured 22 s on one 100 KB line of `8f3a-` repeats, 13 ms
  bounded, on a path that runs per transcript message inside
  `SessionSourceIndexer.sync`.
  ([#1517](https://github.com/use-agent-os/agent-os/issues/1517))

- Text-encoded tool calls the provider layer already hides from the user are
  now executed rather than silently dropped. `_synthesize_text_tool_events`
  gated extraction on `contains_minimax_protocol()`, which recognises only the
  literal `<minimax:tool_call>` wrapper, while `engine.tool_text_compat` —
  which scrubs the same markup from the reply — already recognised the
  `<tvoe_calls>` typo-wrapper, DSML's pipe-prefixed tags and a bare `<invoke>`
  with no wrapper. For those, the leak suppressor hid the protocol so nothing
  looked wrong, and the `write_file` / `create_xlsx` simply never ran.
  `minimax_compat.py` becomes `text_tool_protocol.py` and keys on a
  well-formed `<invoke name="…">` … `</invoke>` pair, accepting DSML's pipe
  prefix in ASCII or fullwidth form and honouring its `string="false"`
  parameter marker by JSON-decoding the body, so `create_xlsx` receives rows
  rather than an escaped string. Synthesis still happens only when no
  structured tool call arrived, and names the turn did not offer are still
  dropped. The plain-JSON fallback now keys on whether anything was
  synthesized rather than whether any XML parsed, so a quoted `<invoke>` for
  an unoffered tool no longer suppresses a genuine trailing JSON call.
  ([#1514](https://github.com/use-agent-os/agent-os/issues/1514))

- Shell denial recording now fingerprints the same request the executor ran.
  `_sandbox_request_for` — which builds the `SandboxRequest` handed to
  `_record_shell_denial` for the §8.3 ledger and §8.5 cache purge — passed no
  `env`, so `request.env` was `{}` and `action_fingerprint`'s `PATH`-keyed
  hash never matched the fingerprint produced through `gate_action` at
  execution; it also only honoured an absolute `workdir`, so a relative one
  (`tests`, `./build`) fell back to the workspace root while `exec_command`
  ran in the resolved subfolder. It now resolves `workdir` through
  `_effective_workdir`, populates `env` through `build_subprocess_env`, and
  `exec_command` / `background_process` pass the resolved `Path(cwd)` to
  `gate_action`.
  ([#1562](https://github.com/use-agent-os/agent-os/issues/1562))

- `> /dev/null` no longer trips workspace lockdown. `_sensitive_shell_block`
  strips null redirections before scanning, but `_shell_write_targets` — the
  only feed into `_workspace_lockdown_shell_block` — ran the redirection
  pattern against the raw command, and `/dev/null` is under no lockdown root,
  so `pip install requests > /dev/null 2>&1` was refused with
  `reason="workspace_lockdown"` naming `/dev/null` as an out-of-workspace
  write. The scanner now routes through `_without_shell_null_redirections`
  first (covering `>`, `2>`, `&>` and `> /dev/null 2>&1`) and drops
  `_NULL_SINK_PATH` from the result afterwards, which is what catches
  `| tee /dev/null`, where the sink is an argument rather than a redirection.
  A real target beside a null sink — `cmd > /etc/passwd 2>/dev/null` — is
  still reported and still blocked. Windows' `NUL` is deliberately left for
  its own issue.
  ([#1545](https://github.com/use-agent-os/agent-os/issues/1545))

- The destructive-intent extractor no longer reads `rm` inside a quoted
  argument as a delete. `_extract_rm_targets` matched `\brm\b` anywhere in
  the command, so `grep -rn "rm" /etc/passwd` extracted `delete /etc/passwd`
  and hit the `/etc` hard block — the one documented as surviving user
  approval, so the operator could not approve past a false positive on a
  read-only command — and `git commit -m "rm the old config"` landed spurious
  `<cwd>/the` and `<cwd>/old` intents in the approval cache. Anchoring to a
  command position was measured and rejected because it misses `sudo rm`,
  `env FOO=1 rm`, `time rm` and `xargs rm`. Instead a quoted span is data
  until something runs it: `_command_spans` returns the unquoted text plus any
  quoted span introduced by a shell-invoking command — `sh`/`bash`/`zsh`/
  `dash`/`ash`/`ksh` with a `-c` flag found anywhere in its option prefix
  (`bash -e -c "…"`, `bash -o pipefail -c "…"`), and `ssh` anywhere in the
  prefix (`ssh -p 22 host "…"`) — so `sh -c "rm -rf /etc/passwd"` keeps its
  hard block while `echo "rm -rf /"` and `cat "rm notes.txt"` do not.
  ([#1349](https://github.com/use-agent-os/agent-os/issues/1349))

- `browser.allowed_domains` now accepts every conventional spelling of an
  entry, and refuses an unusable one at config time. `_domain_allowed`
  compares against `urlparse(url).hostname`, and `configure_browser` only
  lowercased and trimmed the configured entries, so `.example.com`,
  `*.example.com`, `https://example.com`, `example.com/` and `EXAMPLE.COM.`
  could never equal a host and the allowlist matched nothing — failing
  closed, but with a refusal that named the very domain the operator had just
  allowlisted, and no non-empty example in `agentos.toml.example` or
  `docs/configuration.md` to check against. `_normalize_allowed_domain()`
  reduces each entry to the hostname it means through `urlparse`, collapses
  duplicate spellings, and raises naming the accepted format for an entry
  that cannot be a hostname (`://`, `http://`, `?`) rather than dropping it —
  the same shape `normalize_tool_profile` applies to cron tool profiles. A
  blank entry is skipped, not refused. The match itself is unchanged:
  `example.com` still covers `www.example.com` and not `evil-example.com`.
  ([#1478](https://github.com/use-agent-os/agent-os/issues/1478))

- The chat composer's route picker now names the model a turn actually ran on
  while routing is automatic, and stops claiming an override when nothing is
  pinned. Pasting an image labelled the button `Auto · image_model` — a bare
  tier key with no model beside it, and one that appears nowhere in the picker's
  menu, because `router.hold.get` reports pinnable text tiers only. The
  `router_decision` event already carries the model that ran; `useRoutePin` was
  discarding it. It is kept now and the Auto label reads `Auto · c2 · glm-5.2`
  (the full route is repeated in the button's title, which the width-capped
  label elides). Reading the model off the decision is also the only correct
  source: the image branch picks at random among every `supports_image` tier, so
  the model genuinely varies per turn when more than one is configured.
  The `image route` badge, whose tooltip says image turns are routed before the
  pin is applied, is now shown only when a pin actually exists to be bypassed.
  ([#1631](https://github.com/use-agent-os/agent-os/issues/1631))

- `read_spreadsheet` no longer mislabels row numbers or dead-ends its own
  pagination on a sparse `.xlsx` sheet. OpenXML omits empty rows from
  `<sheetData>`, storing each present row's real 1-indexed number on its
  `r` attribute; `_read_xlsx_worksheet` now keys rows by that number
  directly (a sparse map) instead of padding a list up to it, so a sheet
  with data at, say, row 1 and row 5000 reports and paginates against the
  real row numbers throughout, and the tool's own continuation offsets
  reach row 5000 instead of stalling in the gap. Keying by real row number
  also means reading no longer costs anything proportional to how large a
  declared (or crafted/corrupt) row index is, nor does it multiply by how
  many sheets a workbook has before one is selected.
  ([#1149](https://github.com/use-agent-os/agent-os/issues/1149))

## [2026.9.10] - 2026-09-09

### Added

- `agentos --version` prints the installed version and exits. The CLI had no
  way to report its own version: the flag failed with `No such option:
  --version`, there was no `version` command, and the only top-level options
  were `--install-completion`, `--show-completion` and `--help`, so the version
  was reachable only from outside the tool via `uv tool list` or `pip show`.
  The value comes from the existing `importlib.metadata` resolution in
  `agentos/__init__.py`, so there is no second source of truth to drift
  ([#1364](https://github.com/use-agent-os/agent-os/issues/1364)).

- Multiple enabled Slack webhook accounts now register distinct routes
  instead of silently colliding on one. `ChannelManager.collect_webhook_routes()`
  called `create_webhook_route()` without arguments, and every adapter
  defaulted to `/slack/events`; with more than one webhook account enabled,
  Starlette dispatched only to the first matching route, and the rest failed
  signature verification on events meant for them. Config entries with an
  empty `webhook_path` now auto-derive `/slack/events/<account_name>` — but
  only for accounts after the first, so the first enabled webhook account
  keeps `/slack/events` and adding a second account never silently re-paths
  (and 404s) an already-configured one. Duplicate or colliding paths across
  channel entries are now rejected at gateway startup with a descriptive
  error naming both conflicting entries, instead of one adapter silently
  never receiving events
  ([#1022](https://github.com/use-agent-os/agent-os/issues/1022)).

### Changed

- `sessions.send` no longer reads a whole transcript to answer a yes/no
  question. `_persist_user_message` decided one boolean with
  `not bool(await get_transcript(key))`, and an unbounded `get_transcript`
  turns `limit=None` into `LIMIT -1` and builds a `TranscriptEntry` per row —
  so the entire history was read and deserialised on every user message, with
  the cost growing alongside the conversation still in progress. Measured on a
  5,000-entry session: 135.12 ms unbounded against 4.39 ms for a single row.
  The bound is passed through the shared signature probe, since several
  session managers accept the key alone
  ([#1368](https://github.com/use-agent-os/agent-os/issues/1368)).

- The memory session indexer skips transcripts the index already has.
  `SessionSourceIndexer.sync` read every session's full transcript, ran the
  redaction pass over every entry and rendered the whole document — for every
  session up to `max_sessions` (default 1000) — before `index_file` hashed the
  result and returned 0 for anything unchanged. Measured at 377 ms discarded
  per sync over 50 sessions x 200 messages, projecting to roughly 7.5 s at the
  default cap, paid on session start, on the timer, on watch events and ahead
  of memory searches. One batched `store.get_file_mtimes` query now decides
  which sessions need reading; `append_message` touches `updated_at` on every
  append, so a session that gained a message always compares newer and is
  never skipped
  ([#1432](https://github.com/use-agent-os/agent-os/issues/1432)).

### Fixed

- `sessions.truncate` validates `maxMessages` before anything destructive
  runs. `_handle_sessions_truncate` read the value with no validation at all,
  and `bool` is a subclass of `int`: `maxMessages: false` became 0 and wiped
  the entire transcript while answering `ok: true`, `true` kept only the newest
  message, and a string reached the manager's own `< 0` check and raised
  `TypeError` that the dispatcher turned into a raw `INTERNAL_ERROR` carrying
  the Python error string. The new guard raises `ValueError`, which the RPC
  registry already maps to `INVALID_REQUEST`. `maxMessages: 0` stays valid —
  it is the intentional wipe, already gated by the checkpoint/force check
  ([#1371](https://github.com/use-agent-os/agent-os/issues/1371)).

- `projects.update` rejects a boolean `expectedUpdatedAt` instead of comparing
  it, the same class of unvalidated-`bool`-as-`int` defect
  ([#1261](https://github.com/use-agent-os/agent-os/issues/1261)).

- `write_file` records workspace writes when it overwrites an existing file,
  so the artifact-delivery path sees the new content rather than treating the
  turn as having produced nothing
  ([#1205](https://github.com/use-agent-os/agent-os/issues/1205)).

- The docx skill's `replace_text` keeps a paragraph's runs.
  `_replace_text_in_paragraph` joined every run, replaced on the whole string,
  wrote the result into `runs[0]` and emptied the rest — and a run is where
  Word stores character formatting, so bold, italic, underline, font, size and
  colour were discarded for the entire paragraph even when one word changed.
  Nothing errored and the text read correctly, so the document looked right and
  was wrong when opened, against a skill promising "in-place edit-by-run
  (preserves styles)". Every character now stays with the run it came from, and
  a replacement is written into the run owning the first character of its
  match; a `find` spanning runs leaves the surrounding runs' text and
  formatting intact
  ([#1447](https://github.com/use-agent-os/agent-os/issues/1447)).

- The xlsx skill's `set_cell` honours an explicit `null`. `edit_xlsx` wrote
  through `ws.cell(..., value=...)`, and openpyxl's helper ends with `if value
  is not None`, so `{"value": null}` only read the cell: the previous value
  survived while the script counted the edit and exited 0 reporting
  `{"applied": 1}`. Assignment now goes through the property. A sentinel
  separates a missing `value` key from an explicit null, so a typo cannot
  become silent data loss; `0`, `false` and `""` are unaffected
  ([#1260](https://github.com/use-agent-os/agent-os/issues/1260)).

- The xlsx skill's `as_text` produces a text cell rather than a quoted value.
  `_coerce` implemented the flag as `return "'" + value`, but Excel's leading
  apostrophe is an input-mode escape, not cell content — the cell held
  `'=hello` where the caller asked for `=hello`, `len()` was off by one, and
  `inspect_xlsx` reported the quoted string back. The flag was also consulted
  only on the `startswith("=")` branch, so the ISO-8601 coercion ran regardless
  and a timestamp could not be stored as text. `as_text` now suppresses the
  datetime coercion, leaves the value untouched and sets `data_type` and
  `quotePrefix`, and it consumes a leading apostrophe when escaping a formula
  so `"=hello"` and `"'=hello"` land on the same cell
  ([#1358](https://github.com/use-agent-os/agent-os/issues/1358)).

- The xlsx skill accepts inspector-style string merge ranges alongside the
  dictionary merge specs it already took
  ([#1250](https://github.com/use-agent-os/agent-os/issues/1250)).

- pptx text extraction preserves paragraph boundaries, including inside table
  cells, instead of running them together
  ([#1430](https://github.com/use-agent-os/agent-os/issues/1430)).

- The MCP stdio client serialises its requests. Concurrent tool calls against
  one stdio server read from the same `asyncio.StreamReader` and raised
  `RuntimeError: readuntil() called while another coroutine is already waiting
  for incoming data`, so any multi-tool turn touching one server could fail;
  `_send_request` and `_send_notification` now hold an `asyncio.Lock`
  ([#1462](https://github.com/use-agent-os/agent-os/issues/1462)).

- A replaced browser supervisor is stopped outside the registry lock.
  `SupervisorRegistry.get_or_start` tore down the previous supervisor inside
  `self._lock`, and `CDPSupervisor.stop()` is bounded at 5 s on the close call
  plus 5 s on the thread join — paid in full exactly when the connection is
  dead or its URL changed. The registry is process-wide, so one wedged socket
  stalled every other browser path: dialogs, eval, `_drop_session`, the idle
  reaper and gateway teardown. Measured with a 3 s `stop()`, an unrelated
  `get()` blocked 2.70 s; after the change, 0.00 s. `start()`, `stop()` and
  `stop_all()` already followed this rule
  ([#1496](https://github.com/use-agent-os/agent-os/issues/1496)).

- `browser.max_sessions` is enforced when the cap is lowered. `configure_browser`
  dropped live sessions for a `cdp_port` or `enabled` change but not for
  `max_sessions`, `_evict_if_over_cap` was reached only when a *new* session was
  created, and reusing a session refreshes `last_used_at` so the idle reaper
  never took it — so sessions in active use stayed over the new cap
  indefinitely, against a documented "at most `max_sessions` run at once
  (oldest-idle evicted)". Each managed session is a Chromium process and
  lowering the cap is how an operator relieves memory pressure, so the number
  changed in config and nothing changed on the box. The reconfigure path now
  trims to the cap, evicting oldest-idle and logging
  `browser.session_evicted_on_reconfigure`
  ([#1498](https://github.com/use-agent-os/agent-os/issues/1498)).

- Bare day-of-week step expressions match croniter for every start value. The
  `N/M` branch of `_parse_field` built its value set as `range(N, hi + 1, M)`
  with `hi = 7`, correct only when `N == 0`: `7/2` gave `{0}` and `6/2` gave
  `{6}` where both should be `{0,2,4,6}`, and `1/3` included a spurious Sunday.
  croniter treats 7 as a pure alias for 0 rather than an eighth slot, rewrites
  a bare `N/M` to `N-6/M`, and expands to the whole field stepped when the
  start resolves to the true max — now replicated exactly, scoped to the
  bare-value day-of-week branch
  ([#1501](https://github.com/use-agent-os/agent-os/issues/1501)).

- The Microsoft Teams adapter's `edit()` and `delete()` target the right
  conversation. Both resolved a reference with
  `next(iter(self._references.values()))` — whichever conversation was cached
  first — ignoring `message_id` entirely, so with more than one conversation
  cached an edit or delete landed on someone else's thread. `send()` and
  `send_streaming()` in the same file already resolved by key, and now record
  the message-to-conversation mapping the two destructive paths consult, with a
  most-recent fallback for untracked ids
  ([#1494](https://github.com/use-agent-os/agent-os/issues/1494)).

- Telegram keeps Markdown markers out of a link's href. `_render_inline`
  substituted `[text](url)` into an anchor and only then ran the `**`, `__`,
  `~~` and `*` passes, which match anywhere — so a URL carrying them was
  rewritten inside the attribute and Telegram rejected the whole message with
  "can't find end tag of href", losing the reply rather than degrading it. The
  URL is now parked behind a placeholder for those passes while the link text
  stays exposed. `_plain_inline` had the same hazard with a worse outcome —
  `str.replace` removed the characters outright, so a label linked to
  `foo__bar__baz` pointed at `foobarbaz`
  ([#1435](https://github.com/use-agent-os/agent-os/issues/1435)).

- Discord slash commands keep falsy option values and reconstruct subcommands.
  `_handle_interaction` filtered options on truthiness, silently dropping `0`
  and `False`, and never descended into subcommand or subcommand-group options,
  so their names were lost: `/temperature value: 0` arrived as `/temperature`
  and `/agentos status` as `/agentos`. Every leaf value is now appended as-is
  and nested options are walked into the command path
  ([#1229](https://github.com/use-agent-os/agent-os/issues/1229)).

- The email channel bounds IMAP fetch and parse retries. A permanently
  oversized message is quarantined immediately, a transient failure gets a
  bounded number of retries before quarantine, and the per-UID attempt counter
  is pruned to the current poll's UNSEEN set each cycle so it cannot grow
  without bound over the connection's lifetime
  ([#1209](https://github.com/use-agent-os/agent-os/issues/1209)).

- The Ollama provider fails fast and names the cause. It handed `cfg.timeout`
  (120 s by default) to httpx as a single timeout, so the connect phase got the
  whole request budget, and it surfaced failures verbatim — "Request error: All
  connection attempts failed", or a raw 404 carrying Ollama's own JSON. The
  connect phase is now bounded at 5 s while the read timeout stays at
  `cfg.timeout`, since a first token can legitimately wait for a model to load;
  connect failures name the base URL and `ollama serve`, and a 404 mentioning
  the model says to `ollama pull` it. Both messages keep the words
  `classify_provider_error` keys on, so `TRANSPORT_TRANSIENT` and
  `MODEL_NOT_FOUND` classification is preserved
  ([#1366](https://github.com/use-agent-os/agent-os/issues/1366)).

- `agentos upgrade` stops the managed gateway first on Windows. The gateway is
  spawned as `sys.executable`, which inside a uv tool venv is the very
  `Scripts\python.exe` that `uv tool install --force` must replace, so the
  upgrade failed with "Access is denied", could leave the tool directory
  half-replaced, and afterwards `agentos` was gone from PATH. On Windows only,
  a running managed gateway is now stopped before the upgrade and started again
  afterwards with the same bounded version verification; if the upgrade fails
  or times out the gateway is restarted on the previous version rather than
  left down, and `--no-restart` still opts out. An "Access is denied" failure
  also names the recovery
  ([#1365](https://github.com/use-agent-os/agent-os/issues/1365)).

- `web_fetch` clamps a `max_chars` below the documented minimum instead of
  disabling truncation. `_resolve_effective_max_chars()` returned `None` for
  anything under 100 and `_apply_max_chars()` reads `None` as unlimited, so
  `max_chars=1` returned the entire untruncated page — smaller requests
  returning more data than larger ones. Values below 100 are now clamped up to
  it, matching the schema's documented minimum and the env-configured default
  ([#1400](https://github.com/use-agent-os/agent-os/issues/1400)).

- The `./` prefix is stripped without eating a dot-prefix. `str.lstrip("./")`
  takes a character set, not a prefix, so it removed every leading `.` and `/`
  — including the dot that makes a dotfile. In the write policy it ran over
  both the deny pattern and the candidate, so a rule written as `.env*`
  normalised to `env*` and blocked `environment.md`, `envoy.yaml` and
  `env_setup.py`; in the skill tools it mangled the requested name before
  `read_resource` saw it, so a resource called `.eslintrc.json` was reported
  missing
  ([#1244](https://github.com/use-agent-os/agent-os/issues/1244)).

- Underscores survive inside IDENTITY.md field values. `_strip_markdown_inline`
  removed emphasis with `_{1,3}(.*?)_{1,3}` and no boundary condition, so any
  two underscores on a line paired up as a delimiter run and an agent named
  `my_agent_name` was told its name is `myagentname`. CommonMark disallows
  intra-word emphasis with `_`, and the pattern now carries that condition; the
  asterisk branch is deliberately unchanged, since `a*b*c` really is emphasis
  ([#1428](https://github.com/use-agent-os/agent-os/issues/1428)).

- `/file` and `/image` resolve unquoted paths containing spaces.
  `_parse_path_prompt` split unquoted input at the first whitespace, so a path
  pasted from a file manager was truncated at its first space and
  `/file /tmp/data set.csv summarise this` reported `File not found:
  /tmp/data`. The unquoted branch now scans word spans shortest-first for the
  first existing regular file, keeps the remaining words as the prompt, and
  falls back to the first token so a genuinely missing path still reports the
  usual error. Quoted paths are unaffected
  ([#1228](https://github.com/use-agent-os/agent-os/issues/1228)).

## [2026.9.9] - 2026-09-09

### Changed

- Signature probing has one home. `_accepts_keyword_arg` had been copy-pasted
  into four modules that gave three different answers when `inspect.signature`
  raised: `gateway/rpc_sessions.py` returned `True` and passed the keyword
  anyway, `gateway/channel_dispatch.py` and `gateway/context_overflow.py`
  returned `False`, and `engine/runtime.py` had no `try` at all, so the
  exception escaped into its caller. The canonical
  `agentos.compat.inspect_utils.accepts_keyword_arg` returns `False` — the safe
  direction, and what three of the four sites already did, since passing a
  keyword the target does not take raises `TypeError` and fails the turn while
  omitting an optional one leaves the target on its own default. Compaction
  provider resolution is unified the same way
  ([#1201](https://github.com/use-agent-os/agent-os/issues/1201)).

### Fixed

- Telegram polling retries failed callbacks before acknowledging their updates,
  with at most three handling attempts per update. Exhausted updates are logged
  at error level and skipped so later messages can proceed; repeated callback
  IDs are deduplicated before approval handling.
  ([#1027](https://github.com/use-agent-os/agent-os/issues/1027))

- Background tasks spawned with `asyncio.create_task()` keep a strong
  reference for their lifetime. The event loop holds only weak references, so
  a task nothing else points at may be collected mid-execution: Slack's
  interactive-approval dispatch in `_handle_socket_frame` and `_handle_webhook`
  fired `self._handle_slack_interactive(payload)` and dropped the handle, and
  several other fire-and-forget sites did the same. Each now stores its task in
  a set and discards it from a done callback, so an approval press cannot
  vanish between the button and the handler
  ([#1033](https://github.com/use-agent-os/agent-os/issues/1033)).

- A DuckDuckGo outage now reads as an outage instead of a quiet zero-result
  search. `DuckDuckGoProvider.search()` swallowed every `httpx.HTTPError` and
  returned `[]` unless it was built with `diagnostics=True`, so a 403, a 429 or
  a timeout was indistinguishable from "nothing matched" — and nothing set that
  flag: `_search_provider_kwargs()` in `tools/builtin/web.py` singled
  DuckDuckGo out to receive `diagnostics=_active_search_diagnostics`, which is
  `False` on a default gateway, so the constructor default was overridden to
  off at the one call site that mattered. Both layers move: the provider
  defaults to reporting and classifies the failure the way its Brave and Tavily
  siblings already do (401/403 `auth`, 429 `rate_limit`, other statuses `http`,
  plus `timeout` and `network`, each carrying `status_code` and `retryable`),
  and the tool boundary only ever turns diagnostics *on*. `diagnostics=False`
  stays as an explicit opt-out for a caller that depends on `search()` never
  raising; `run_web_search_payload` already routes anything raised into its
  `ok: false` envelope, so the tool contract is unchanged
  ([#1122](https://github.com/use-agent-os/agent-os/issues/1122)).

- `bankr` and `openai_responses` failures classify like every other
  OpenAI-compatible provider instead of falling through to `UNKNOWN`. Both are
  real registered providers, and both declare `failure_family="openai_compat"`
  in `provider/registry.py`, but neither appeared in the hand-kept
  `_OPENAI_COMPAT_PROVIDERS` literal in `provider/failures.py`, so their 401,
  402 and 429 lost the auth / credit / rate-limit semantics the runtime uses to
  choose `FAIL_CONFIG` or `FALLBACK_PROVIDER`. The literal was the wrong shape
  rather than merely two names short: it had drifted to six missing providers
  (`bankr`, `openai_responses`, `github_copilot`, `openai_codex`,
  `byteplus_coding_plan`, `volcengine_coding_plan`), and #775 reported the
  `bankr` half a while ago without the fix landing. It is now derived from the
  registry's own `failure_family` field, with a test asserting the two files
  agree in both directions
  ([#1126](https://github.com/use-agent-os/agent-os/issues/1126)).

- A local version label containing `dev` or `post` no longer demotes a final
  release. `parse_version()` in `compat/version_utils.py` already captured
  `+local` into its own regex group, but the fallbacks for a bare `.post` /
  `.dev` segment re-scanned the *whole* raw string with `re.search`, and the
  optional `[._-]?` delimiter let those patterns match anywhere — including
  inside the label. `2026.7.18+dev` parsed as `.dev0` and `2026.7.18+postgres`
  as `.post0`, so a released build sorted as a pre-release and `is_newer()`
  inverted, producing spurious upgrade notices and wrong version-skew answers.
  PEP 440 says a local label must not affect ordering. The regex now names the
  `post` and `dev` literals (`post_l` / `dev_l`), so "was the segment present"
  is answered by the anchored match instead of a re-scan; a bare `.post` /
  `.dev` still means 0, and `+dev`, `+postgres`, `+device` and `+local.post1`
  are ignored for ordering
  ([#1130](https://github.com/use-agent-os/agent-os/issues/1130)).

- The Discord channel reconnects with bounded exponential backoff instead of
  dying on the first failed attempt. `DiscordChannelConfig` declared
  `reconnect_max_retries` and `reconnect_base_delay_s` and nothing consumed
  them: the reconnects triggered by `ConnectionClosed`, Op 7 (Reconnect) and
  Op 9 (Invalid Session) ran with no exception handling and no delay, so one
  transient outage, bad resume URL or handshake timeout raised out of
  `_dispatch_loop` and silently terminated `_dispatch_task`. `_connected` was
  cleared only in `stop()`, so `is_connected()` kept answering `True` for a
  channel that was completely deaf. Both settings are now wired into
  `_reconnect()`, consecutive failures back off as
  `min(60.0, base_delay * 2 ** (failures - 1))` and reset on success, and a
  done callback on the dispatch task marks the channel dead and cancels the
  heartbeat so `is_connected()` reports the truth
  ([#1133](https://github.com/use-agent-os/agent-os/issues/1133)).

- Coroutines call `asyncio.get_running_loop()` rather than the deprecated
  `asyncio.get_event_loop()`. Inside a running coroutine the latter is
  deprecated from Python 3.10 on and raises `RuntimeError` in a background
  worker thread that has no OS-thread default loop. The replacement covers the
  filesystem tools (`read_file`, `read_spreadsheet`, `write_file`, `edit_file`,
  `list_dir`, `glob_search`, `grep_search`), the media tools, `apply_patch`,
  the CDP browser supervisor, `load_workspace_files_async`, memory sync polling
  and the coalesced-message drain in `channel_dispatch`
  ([#1136](https://github.com/use-agent-os/agent-os/issues/1136)).

- The email channel addresses messages by IMAP UID instead of sequence number.
  `search`, `fetch` and `store` operate on sequence numbers, which shift
  whenever any other client expunges the monitored mailbox (RFC 3501
  §2.3.1.2) — so an expunge during a poll could make `_fetch_one` read the
  wrong message and `_mark_seen` flag the wrong one, and flagging an oversized
  message shifted the numbers for the rest of the batch. `_fetch_unseen` now
  issues `uid("SEARCH", "UNSEEN")`, and the fetch and store paths use their
  `uid` equivalents, so an identifier stays bound to the message it named
  ([#1162](https://github.com/use-agent-os/agent-os/issues/1162)).

- `DiscordChannel.send_file` reopens the upload body on every retry. The file
  handle was opened outside `retry_request` and the same object handed to each
  attempt, but `retry_request` re-invokes its callable on 429, on
  500/502/503/504 and on `ConnectError`/`TimeoutException` — by then the first
  attempt has read the stream to EOF, so httpx sent a 0-byte body, Discord
  stored an empty file, and `raise_for_status()` saw the 200 for that empty
  upload. Nothing raised: silent corruption, on the rate-limit path that is by
  far Discord's most likely retry trigger. The body is now opened inside the
  retried callable, the way `SlackChannel.send_file` already did it
  ([#1164](https://github.com/use-agent-os/agent-os/issues/1164)).

- A prepend hunk lands at the top of the file. `_parse_hunk_header` already
  anticipates `old_start == 0`, so `@@ -0,0 +1,N @@` is a supported input
  shape, but `_apply_hunk` converted it with `pos = hunk.old_start - 1`, and
  the resulting `-1` made the splice `result[:pos] + new_lines +
  result[pos + hunk.old_count :]` resolve to `result[:-1] + new_lines +
  result[-1:]` — the new lines were inserted *before the last line* of the
  file, and the tool reported `1 file(s) modified` and exited clean either way.
  `pos` is now clamped with `max(hunk.old_start - 1, 0)`, so a zero start means
  the top of the file
  ([#1166](https://github.com/use-agent-os/agent-os/issues/1166)).

- `apply_patch` applies its operations atomically. `_apply_ops` wrote each
  operation to disk as it iterated, so a patch whose second op failed left the
  first one committed — and because the exception escapes `apply_patch` before
  the bookkeeping at the end of the call, `_record_workspace_file_writes`,
  `_notify_memory_source_writes` and `_notify_bootstrap_source_writes` were all
  skipped, leaving the filesystem mutated while the runtime's view of it was
  not, so artifact delivery and memory indexing silently disagreed with disk.
  A new `_plan_ops` resolves every op and runs every hunk in memory before
  anything is written, so the predictable failures — missing file, existing
  file, context mismatch — are raised against a clean workspace
  ([#1169](https://github.com/use-agent-os/agent-os/issues/1169)).

- Cancelling in-flight tasks skips the reservation tokens parked alongside
  them. `try_acquire` inserts a bare `object()` into `self._tasks` to make the
  cap check atomic — the `# type: ignore[arg-type]` on that insert was the set
  knowingly violating its own `set[asyncio.Task[Any]]` annotation — and
  `cancel_all` then called `.cancel()` on every member. The token raised
  `AttributeError: 'object' object has no attribute 'cancel'` partway through
  the loop, which aborted both the remaining cancellations and the `gather`,
  leaving real work running through a shutdown; `_dispatch` calls
  `try_acquire(_reservation_token)` with a bare `object()`, so the path is
  live. `cancel_all` now filters to `isinstance(t, asyncio.Task)` before
  cancelling ([#1172](https://github.com/use-agent-os/agent-os/issues/1172)).

- Printed command hints are quoted for the platform they will be pasted into.
  Every "next step" line AgentOS prints is meant to go straight back into the
  user's shell, and each site built it with `shlex.quote`, which knows only
  POSIX rules — on Windows a config path with a space came back as
  `--config 'C:\Program Files\Agent OS\x.toml'`, which neither `cmd.exe` nor
  PowerShell parses as one argument, and Windows is where paths with spaces are
  most common, so the hint broke exactly where it was needed most. A new
  `src/agentos/cli_quoting.py` holds one `quote_cli_arg` (POSIX `shlex.quote`;
  on Windows, double quotes only when the value actually needs them) and one
  `config_cli_arg` for the ` --config <path>` suffix that five call sites had
  each been assembling by hand
  ([#1180](https://github.com/use-agent-os/agent-os/issues/1180)).

- `sessions.preview` reads a bounded window of each transcript. The
  120-character snippet of the last message was built by calling
  `get_transcript(session_id, limit=-1)` for every session in the list, so
  previewing 50 long-running sessions read and deserialized 50 complete
  histories to look at their tails. The preview now reads through
  `get_recent_transcript`: 10 entries first, widened once to 50 when the tail
  is all tool traffic and holds no user or assistant message to show, and
  stopped early once the window already covers the whole session. Storage
  without a `get_recent_transcript` keeps the full read rather than losing the
  preview entirely, and the snippet itself is unchanged
  ([#1186](https://github.com/use-agent-os/agent-os/issues/1186)).

- `_emit_metric` logs the recording failures it used to swallow. It writes the
  metric log line, then records to Prometheus inside a `try` whose
  `except Exception` was a bare `pass`, so a metric that never reached the
  registry looked exactly like one that did — the line above says it was
  emitted either way, and an operator chasing a counter that stopped moving had
  nothing to go on. The failure is now logged at debug with the metric name and
  the exception type and message. Debug rather than warning because this is an
  observability gap, not a turn failure, and it must not add noise to a working
  turn: `record_metric` already swallows and debug-logs its own registry
  errors, so what actually reaches this handler is the deferred import or the
  label build failing — exactly the case where the counter silently stops and
  nothing says why
  ([#1188](https://github.com/use-agent-os/agent-os/issues/1188)).

- A cancelled channel reply is counted, and labelled apart from a delivery
  error. `_reply_done` read the outcome as
  `exc = t.exception() if not t.cancelled() else None` — the guard is needed,
  since `exception()` raises on a cancelled task, but it also sent a real
  cancellation down the `exc is None` path, which emitted nothing. So
  `turn_cancellations_total` never counted an actual cancelled reply, and
  delivery exceptions were the only thing it did count. Both terminal outcomes
  now record on the same counter with distinct `reason` labels —
  `reply_task_cancelled`, logged at info, and `reply_task_error`, logged at
  error with `exc_info` as before — so an operator can tell an interrupted turn
  from a broken delivery. The metric name is unchanged
  ([#1190](https://github.com/use-agent-os/agent-os/issues/1190)).

- A gateway with no session backend answers `UNAVAILABLE` rather than
  `NOT_FOUND`. Every session handler guarded `ctx.session_manager` and its
  storage with `raise KeyError("No session manager available")`, and
  `RpcRegistry.dispatch` maps `KeyError` to `NOT_FOUND` — a permanent,
  non-retryable verdict for a condition that is neither permanent nor about the
  key, and indistinguishable from a real lookup miss for any caller whose
  `except KeyError:` was written to catch only the latter. The handlers now
  raise `RpcUnavailableError`, which is already what
  `rpc_chat._require_chat_session_manager`, `rpc_memory` and `rpc_sessions`
  itself raise for exactly this shape
  ([#1192](https://github.com/use-agent-os/agent-os/issues/1192)).

- RPC parameter validation no longer rests on a bare `assert`. Four handlers
  narrowed `params: dict | None` with `assert isinstance(params, dict)`, and
  `python -O` / `PYTHONOPTIMIZE=1` strip assertions, so on an optimized
  interpreter the narrowing promised to mypy is not the narrowing the runtime
  gets. Scoped honestly: in all four the assert is preceded by
  `_require_key(params)` or `_require_name(params)`, both of which already
  raise `ValueError` on a non-mapping, so the `TypeError` was not reachable
  today — the defect is that the `INVALID_REQUEST` guarantee rested on that
  call ordering plus an interpreter flag rather than on the guard itself.
  Each site now validates explicitly
  ([#1194](https://github.com/use-agent-os/agent-os/issues/1194)).

- Router code targets match `C++`, `C#` and `.NET` regardless of what sits
  next to them. `_CODE_TARGET_RE` wrapped all three inside one
  `\b(?:...)\b` alternation, and since `+` and `#` are non-word characters and
  `.net` opens with one, that group silently required a word character on the
  *wrong* side: immediately after `c++`/`c#`, so `"Translate this to C++."`
  never matched, and immediately before `.net`, so `"to .NET"` never matched
  when preceded by whitespace — while `C++17` and `ASP.NET` matched by
  accident, satisfying the wrong-side requirement. Inverting the assertion
  would have swapped which half broke. The three names are instead pulled out
  of the shared group and given a `\b` on their word-character edge only —
  `+`, `#` and a leading `.` cannot blend into a surrounding identifier — so
  the sentence-boundary spellings and the attached ones (`C++17`, `C#7`,
  `ASP.NET`) all match
  ([#1198](https://github.com/use-agent-os/agent-os/issues/1198)).

- `git_commit(files=[])` stages nothing instead of everything. The branch was
  chosen with `if files:`, and `bool([])` is `False`, so an explicitly empty
  list took the same path as an omitted argument and ran `git add -A`: a caller
  asking to commit only what it had already staged got the entire working tree
  instead, including untracked files it never named — an untracked
  `secret.txt` sitting beside the staged change lands in the commit. Two
  different intents had been collapsed into one branch by a truthiness test.
  The check is now `if files is None` for `git add -A` and `elif files` for the
  named paths, so an empty list falls through to the commit with whatever the
  caller had staged
  ([#1203](https://github.com/use-agent-os/agent-os/issues/1203)).

- `events_wait` no longer hands `recv_event` a timeout above the five-minute
  cap. On coarse clocks (Windows ticks at ~15ms) two `time.monotonic()` reads
  inside one tick reduce the remaining wait to `(t + cap) - t`, which rounds a
  hair above `cap` for many values of `t`; the remaining wait is now re-clamped
  to the capped timeout on every loop iteration.

### Security

- Host credential files are hard-blocked wherever they appear, not only under
  the directories `_SENSITIVE_PREFIXES` already named. The denylist matched on
  directory prefixes, so a credential file outside one of them —
  `~/.dockercfg`, `~/.git-credentials`, `~/.htpasswd`, `~/.pgpass`, `~/_netrc`
  — reached the executor unguarded. Those names are now derived from the
  credential-file list in `redact.py`, the module that already knows which
  files carry secrets, with a guard test asserting the two stay in sync, and
  they are blocked in the destructive-target gate and the read gate alike,
  including with Windows separators. `sensitive_path_in_text` also scans the
  expanded spelling before the raw text: the unexpanded `${HOME}/.npmrc` yields
  a bare `/.npmrc` because `}` is a token edge the same way `$` is, and without
  the reorder that tail would be reported in place of the `~/.npmrc` prefix the
  expansion resolves to — the parity #985 exists to protect. Nothing that was
  blocked before stopped being blocked
  ([#981](https://github.com/use-agent-os/agent-os/issues/981)).

- `agentos skills update` enforces the security scan that `skills install`
  enforces. `SkillInstaller.update()` called `self.install(..., force=True)`,
  and `force=True` is exactly the flag that bypasses the scan verdict, so
  updating a skill installed dangerous content that a fresh install of the same
  skill would have refused. `update()` now passes `force=False`. The reporting
  half is fixed with it: `_handle_skills_update` built its result from
  `success`, `name` and `message` and dropped the `scan` object entirely, so a
  caller had no way to see why an update was refused — it now carries
  `scan_verdict` and `scan_findings` when present, matching
  `_handle_skills_install`, and the CLI prints the verdict
  ([#988](https://github.com/use-agent-os/agent-os/issues/988)).

- `web_search` fences result titles and snippets before the model reads them.
  Every other path that pulls remote text into the model's context wraps it in
  the untrusted envelope — `web_fetch.py`, `web.py`, `browser.py` — and
  `_search_payload` passed `title` and `snippet` through raw. Those two fields
  are written by whoever ranks for the query, so an attacker who gets a page
  ranked for a query the agent runs landed unfenced text next to the operator's
  own instructions; #688 shipped the `source` tag but not this half. The tool
  result now wraps each result's `title` and `snippet` in
  `wrap_untrusted_boundary`, tagged with that result's own URL and falling back
  to the provider tag and then the tool name. `url` and `source` are untouched,
  so links stay clickable and the existing origin tag keeps working
  ([#1132](https://github.com/use-agent-os/agent-os/issues/1132)).

- `~/.config/gh`, `~/.anthropic`, `~/.openai` and `~/.vault-token` join
  `_SENSITIVE_PREFIXES`. The denylist already guarded `~/.ssh`, `~/.aws`,
  `~/.azure`, `~/.config/gcloud`, `~/.docker/config`, `~/.kube`, `~/.npmrc`,
  `~/.pypirc`, `~/.netrc`, `~/.gnupg` and `~/.password-store`, but none of
  those four. `~/.config/gh/hosts.yml` is the one that matters most: AgentOS
  agents run `gh` routinely, so a live GitHub token sat in a path the sandbox
  did not consider sensitive, immediately beside an entry that already protects
  `~/.npmrc` ([#1138](https://github.com/use-agent-os/agent-os/issues/1138)).

## [2026.9.7] - 2026-09-07

### Fixed

- Day-of-week ranges that end at `SUN` parse again. `_parse_field` substituted
  every day name with a single number, and `sun` is always 0 there, so
  `SAT-SUN` reached the range check as `6-0` and `MON-SUN` as `1-0` — reversed
  ranges, rejected with `CronParseError: Range start > end in field
  'day_of_week'`. POSIX cron spells Sunday both 0 and 7 and reads the trailing
  one as 7, which the parser already honoured for the numeric spelling: `WED-7`
  worked while the `WED-SUN` a user would actually type did not. Names are now
  substituted per token instead of by whole-string replace, so a `SUN` at the
  upper bound of a range resolves to 7 unless the range already starts at
  Sunday — `SAT-SUN` is `{0, 6}`, `MON-SUN` the whole week, and `SUN-WED` /
  `SUN-SUN` keep the days they name
  ([#1063](https://github.com/use-agent-os/agent-os/issues/1063)).
- A JSON-RPC error whose `error` member is not an object no longer kills the
  command with an `AttributeError`. `RpcError.__init__` in
  `senior-unilp-manager` and `poolsdotfun-token-launcher` read the payload as
  a dict unconditionally — `error.get("message", error)`. The spec says
  `error` is an object, but nodes and proxies really do answer with a bare
  string (`{"error": "rate limit exceeded"}`) or null, and each of those
  raised `AttributeError: 'str' object has no attribute 'get'` *inside the
  exception constructor*, so the traceback escaped every `except RpcError`
  that `plan.py`, `pools_write.py` and `rpc.batch()` already have. `batch()`
  was the worst case: a per-call error is meant to land in its own result slot
  so one bad pool cannot abort a 40-pool sweep, and a string payload aborted
  it anyway. The constructor now reads `code`/`data` only when the payload is
  a mapping and falls back to the payload itself for the message, matching
  what `robinhood-chain-stocks` already does; `raw` still carries whatever
  came back and the dict path is unchanged
  ([#974](https://github.com/use-agent-os/agent-os/issues/974)).
- Bundled skill scripts refuse endpoints that are not `http(s)`. Every one of
  them reaches `urllib.request.urlopen`, which speaks `file:`, `ftp:` and
  `data:` just as happily as HTTP, so an endpoint taken from argv or the
  environment was an arbitrary local-file read: `watch_http_json.py --url
  file:///etc/passwd` reported the file's contents on every cron tick, and
  `--rpc file://…` did the same through the `poolsdotfun-token-launcher` and
  `senior-unilp-manager` JSON-RPC clients. The `senior-unilp-manager` client
  was doubly exposed — it took `rpc_url or resolve_rpc_url(chain)`, so an
  override skipped the resolver and every check in it. Each entry point now
  validates the scheme and host with `urlsplit` before the URL reaches
  `urlopen`, matching the guard `robinhood-chain-stocks` already carries, and
  the watcher tests serve their fixtures over loopback HTTP instead of
  `file://` ([#1065](https://github.com/use-agent-os/agent-os/issues/1065)).
- The sensitive-path denylist now expands `$VAR`/`${VAR}` before it decides,
  so the hard block cannot be side-stepped by spelling a home directory as a
  variable. Tool dispatch ends in a shell, so `cat $HOME/.ssh/config` reaches
  the syscall as `~/.ssh/config` while the scanner only ever saw the literal
  text — a display-vs-executor drift that gave all 19 entries in
  `_SENSITIVE_PREFIXES` a second, unguarded spelling. The leading `$` is
  stripped as a token edge, so `$HOME/.ssh/config` arrived at the matcher as
  the relative-looking `HOME/.ssh/config` and faced only the narrow
  leaf-marker fallback; `cat $HOME/.aws/credentials`, `cp $HOME/.kube/config
  /tmp/leak.txt`, `cat ${HOME}/.gnupg/secring.gpg` and `rm -rf $HOME/.ssh` all
  ran at the real `exec_command` boundary, past a block that is meant to
  survive user approval. `sensitive_path_marker()` expands before choosing a
  matcher, `sensitive_path_in_text()` re-scans the expanded text when the
  literal scan comes up empty, and `_is_root_target()` expands for the same
  reason — `rm -rf $ROOTDIR` is a root wipe the literal text hides. Undefined
  names are left as written, so nothing new matches on a host where the
  variable does not exist, and the workspace exception still applies to the
  expanded path
  ([#985](https://github.com/use-agent-os/agent-os/issues/985)).
- `agentos upgrade` keeps the operator's real `PATH` on Windows. Windows
  environment variables are case-insensitive and the OS spells the search path
  `Path`, but `hardened_path_env` copied the environment into a plain dict —
  which is case-*sensitive* — then read `env.get("PATH", "")` and got nothing.
  It wrote the fallback login dirs back under a brand-new `PATH` key, so the
  environment carried two competing variables and the one the upgrade
  subprocess reads no longer contained `uv`, `pipx`, or anything else the user
  had installed. `resolve_tool` compounded it by reading `hardened["PATH"]`
  directly: the miss handed `shutil.which` a `None` path, falling back to the
  un-hardened process environment the helper exists to replace. Both now
  resolve the key case-insensitively on Windows and write back to whichever
  spelling was already there; POSIX still treats `PATH` and `Path` as the
  different variables they are
  ([#1069](https://github.com/use-agent-os/agent-os/issues/1069)).
- A tool result too large for the whole disk budget is refused before the
  store is pruned, instead of after every record in it has been deleted.
  `_prune_to_fit` took the oldest records off one at a time chasing room for a
  snapshot that could never fit, and raised `ToolResultStoreBudgetError` only
  once the store was empty; the caller in `agent.py` logs a `skipped` metric
  and carries on, so unrelated records went to zero with nothing in the
  transcript to say so. The budget check now runs first and nothing on disk is
  touched. Pruning is unchanged for writes that can fit — the oldest records
  still come off, and only as many as needed — and the trailing raise it
  replaces was unreachable in every other case, since an emptied store always
  satisfies the loop's own exit test
  ([#996](https://github.com/use-agent-os/agent-os/issues/996)).
- The browser `eval` SSRF pre-scan now sees obfuscated targets. It matched
  only literal `http(s)://` text, so three spellings of a private or
  cloud-metadata URL reached the evaluator unblocked: protocol-relative
  `fetch('//169.254.169.254/latest/meta-data/')`, which inherits the page's
  scheme and lands on exactly the same address; the loopback form
  `fetch('//127.0.0.1:8080/admin')`; and a protocol split across literals,
  `fetch('htt' + 'p://169.254.169.254/…')`. This scan is the *only* network
  guard the eval action gets — the post-eval page-URL recheck fires when the
  page navigates, and a direct `fetch` never navigates — while the denylist
  layer that would otherwise catch `fetch` is opt-in and off by default. The
  scan now also screens protocol-relative targets and the concatenation of
  every decoded string literal, reusing the split-token technique the denylist
  already had. A protocol-relative target is read only from a string literal
  that is entirely the URL, so a `//` line comment stays a comment, and a
  candidate the scan *derived* rather than read counts only once its host
  resolves to a private or metadata address — otherwise `'base' + '//a/b'`
  would be refused as readily as `'//127.0.0.1/x'`
  ([#1092](https://github.com/use-agent-os/agent-os/issues/1092)).
- `code_exec` removes its ephemeral working directory on every exit, not just
  the one path that happened to own the cleanup. `execute_code` creates the
  directory with `tempfile.mkdtemp(prefix="agentos_exec_")` whenever no
  workspace is configured, but the `shutil.rmtree` hung off the `finally` of
  the non-sandbox branch alone. Every exit from the sandbox branch — gate
  denial, a backend that raised, an escalation denial, a subprocess timeout, a
  spawn error, and the success path too — returned past it and left one
  directory behind per call, growing without bound on a long-running agent.
  The whole execution now sits inside the try whose `finally` owns the
  cleanup, so there is one exit path for the tempdir instead of six that skip
  it. A configured workspace still sets no `cleanup_dir` and is never removed
  ([#1010](https://github.com/use-agent-os/agent-os/issues/1010)).
- A replacement agent task stays in `AgentTaskRegistry` when its predecessor
  finishes winding down. Cancellation is not synchronous: `register()` may put
  a new task under a session key while the cancelled one is still settling,
  and the predecessor's done-callback then popped the key unconditionally —
  evicting a task that is still running. Abort and status queries went blind
  to it, so a session could be left with an unreachable agent turn that no
  later cancel could reach. `_on_done` now removes the entry only when the
  registry still holds the task the callback belongs to, leaving a replacement
  registered
  ([#1026](https://github.com/use-agent-os/agent-os/issues/1026)).
- `code_exec` blocks destructive calls reached through `compile`, `getattr`
  and `builtins.__import__`. The AST scan added in #848 read `eval`/`exec`
  arguments as string expressions only, so wrapping the same source in a code
  carrier walked straight past it: `exec(compile("import os; os.remove('/x')",
  "<s>", "exec"))` was allowed, and so was the renamed carrier `c = compile;
  exec(c(...))`. Two more spellings of the same call bypassed the module
  resolver — `getattr(os, "sys" + "tem")("rm -rf /")`, whose callee is a
  `Call` rather than an `Attribute` and therefore never reached the attribute
  branch, and `builtins.__import__("os")` / `getattr(builtins,
  "__import__")("os")`, which the resolver only recognised in its bare
  `__import__` spelling. `_eval_const_str` now resolves a `compile(...)` call
  to its `source` argument (positional or keyword) with local aliases tracked
  through `visit_Assign`, a new `_resolve_getattr_target` resolves both halves
  of a `getattr` statically, and the module resolver accepts `__import__`
  through an attribute or a dynamically fetched callee
  ([#1102](https://github.com/use-agent-os/agent-os/issues/1102)).
- The fork-bomb hard block matches the fork bomb. `:(){ :|:& };:` was written
  into `_HARD_BLOCK_PATTERNS` as a raw string, so `re` read `(){ :\|:& }` as a
  *group* and `{ … }` as a quantifier: the pattern compiled to an empty
  capture followed by literal text, and the classic one-liner a scheduled
  prompt could carry went unblocked. The parens, braces and separators are now
  escaped and joined with `\s*`, so the bomb is caught with or without the
  whitespace variations it is usually pasted with
  ([#998](https://github.com/use-agent-os/agent-os/issues/998)).
- `read_spreadsheet` no longer shreds CSV and TSV rows that contain a
  multiline quoted field. `_read_delimited_rows` handed `csv.reader` the
  output of `text.splitlines()`, which cuts on the newline *inside* a quoted
  cell — a perfectly valid `"line one\nline two"` address or note field became
  two half-parsed rows, silently misaligning every column after it. The reader
  now consumes an `io.StringIO` over the whole text, which is what
  `csv.reader` expects, so embedded newlines stay inside their cell
  ([#1023](https://github.com/use-agent-os/agent-os/issues/1023)).
- A Markdown table with a ragged row renders on Telegram instead of raising.
  `_render_table` unpacked two-column rows as `label, value = row` and used
  `zip(..., strict=True)` for wider ones, so any row whose cell count differed
  from the header — routine in model-generated Markdown, where a trailing
  empty cell or an extra pipe is common — raised `ValueError` out of the
  formatter and cost the user the whole message. Rows are now padded or
  truncated to the header's column count, and the parser stops discarding the
  remainder of a table at the first ragged row
  ([#1031](https://github.com/use-agent-os/agent-os/issues/1031)).
- Microsoft Teams streaming sends the text of the chunk it was called for.
  The `_send` closure read `accumulated` from the enclosing scope while its
  sibling `_edit` bound the same value as a default argument; because the
  callback runs inside `adapter.continue_conversation` after the loop has
  moved on, the first message of a stream could go out carrying a later
  chunk's text — or, if the turn finished first, the whole answer duplicated.
  `_send` now binds the text by value the way `_edit` does
  ([#1046](https://github.com/use-agent-os/agent-os/issues/1046)).
- `agentos skills publish` reports a failed fork as a failure and exits
  non-zero. The publisher called `gh repo fork` and then `await proc.wait()`
  without ever reading the return code, so a missing `gh` auth, a rate limit
  or a repo that cannot be forked still produced `Fork created, use branch
  'skill/<name>' to submit` — advice for a fork that does not exist. The CLI
  compounded it by printing `Failed:` and exiting 0, so scripted publishes
  reported success. The fork's exit status and stderr are now checked and
  surfaced in the message, and the command raises `typer.Exit(1)` on failure
  ([#1050](https://github.com/use-agent-os/agent-os/issues/1050)).
- Bundled skill scripts create the parent directory of their `--out` /
  `--output` path. Seven entry points — `docx`, `xlsx`, `pdf-toolkit`,
  `multi-search-engine`, and the `robinhood-chain-stocks` and
  `robinhood-rwa-addresses` card writers — went straight to `write_text`, so
  the natural `--out reports/summary.json` died with `FileNotFoundError` after
  the expensive work was already done, losing the result. Each now calls
  `mkdir(parents=True, exist_ok=True)` on the parent before writing
  ([#1055](https://github.com/use-agent-os/agent-os/issues/1055)).

## [2026.9.6] - 2026-09-06

### Fixed

- Two commands AgentOS printed or documented now work when followed.
  `docs/cli.md` and `README.product.md` told users to run `agentos config set
  gateway.port 18791`; there is no `[gateway]` table — the listen port is
  top-level `port` on `GatewayConfig`, which is `extra = forbid` — so the
  copy-pasted line exited 1 with `Key not found` and never changed the port.
  Both examples now say `agentos config set port 18791`. They deliberately do
  not pass `--config ~/.agentos/config.toml`: `resolve_config_path()` loads the
  *first* of `AGENTOS_GATEWAY_CONFIG_PATH`, `./agentos.toml` and
  `~/.agentos/config.toml` that exists, so hardcoding the last of the three
  writes to a file the gateway may not read — exiting 0 and printing "Restart
  the gateway to apply this setting" while the port silently does not change,
  which is harder to debug than the original error. Separately, `channels add`
  and `channels edit` printed `Verify: uv run agentos channels status <name>
  --json`; `uv` is not present on a pipx or pip install — both documented
  install methods — so that hint exited 127, while the line directly above it
  already printed a plain `agentos gateway restart`. The `uv run ` prefix is
  dropped. A test now runs every `agentos config set` example in both docs
  files through the CLI and fails if one does not exit 0
  ([#840](https://github.com/use-agent-os/agent-os/issues/840),
  [#835](https://github.com/use-agent-os/agent-os/issues/835)).
- Memory search stops re-scanning the workspace on every query once a session
  delta is pending. `MemorySyncManager.sync()` lets a pending delta bypass the
  clean-search fast path, but it consumed that delta only when a session
  indexer was configured. Session indexing is off by default, and with it off
  `_do_session_sync()` is a successful no-op, so nothing ever cleared the
  delta: after a single message every later search took the slow path and
  walked the workspace tree again, even with no new messages and no file
  changes. The reset now keys off whether the sync succeeded rather than
  whether an indexer exists, so one completed search-time sync settles the
  delta and the next unchanged search takes the fast path. New message
  notifications, dirty file state, and `force=True` still sync as before, and
  an enabled indexer that fails mid-search still keeps its delta pending for
  the next retry
  ([#956](https://github.com/use-agent-os/agent-os/issues/956)).
- Turn admission reserves spend headroom instead of only checking it, so a
  concurrent subagent fan-out can no longer overshoot a `[budgets]` ceiling by
  the width of the fan-out. Spend is recorded by `UsageTracker.add()` only as a
  turn burns tokens, so children dispatched at once by `SubagentManager.spawn`
  all read the same pre-fan-out snapshot and all cleared the same limit — with
  `max_concurrent=5`, five full turns past a ceiling the code documented as
  bounded by one. `UsageTracker.reserve_turn_budget()` now checks and reserves
  in a single synchronous call and books the hold against every ledger scope
  the session bills to (session, gateway daily, agent daily, channel daily);
  `TurnRunner._run_turn` releases it in a `finally`, so success, error,
  cancellation, and an abandoned turn all hand the headroom straight back. The
  hold is sized by the new `budgets.turn_reservation` key (default `$0.25`,
  `0` to opt out), and because it lives only for its own turn it never shrinks
  a ceiling for turns that run one after another. The re-check between
  iterations inside a turn still weighs recorded spend only, so no turn is
  stopped by its own reservation
  ([#823](https://github.com/use-agent-os/agent-os/issues/823)).
- The bundled `gmgn-holder-analysis` script prints usage instead of crashing
  when it is run without arguments. `analyze.py` read `sys.argv[1]` and
  `sys.argv[2]` at import time with no length check, so `analyze.py` on its own
  and `analyze.py --help` both died with an unhandled `IndexError` traceback
  rather than telling the caller what the script wants. It now answers `-h` and
  `--help` on stdout with exit 0, and a missing token address or chain with
  `Usage: analyze.py <token_address> <chain> [zh|en]` on stderr and exit 2 —
  the same guard its sibling `gmgn-wallet-score` script already carries
  ([#957](https://github.com/use-agent-os/agent-os/issues/957)).
- The MCP `stdio` client speaks the transport's newline framing instead of
  LSP-style `Content-Length` headers. `MCPStdioClient` wrote
  `Content-Length: N\r\n\r\n<body>` to the server's stdin and rejected any
  reply that did not carry the same header (`Missing Content-Length header in
  response`), so no spec-compliant MCP stdio server could be used at all —
  the reference `@modelcontextprotocol/server-*` implementations included.
  Requests now go out as one compact JSON-RPC object per line, and a reply is
  read up to the newline delimiter and matched to its request id, so a server
  that interleaves `notifications/message` or `notifications/tools/list_changed`
  with its replies is followed rather than being reported as the result of
  whichever request was in flight. The existing short-read guarantees are kept:
  a message split across pipe writes is reassembled rather than truncated, and
  EOF before the delimiter raises a clear error instead of reaching
  `json.loads` as a partial line. A message past the 64 KiB asyncio pipe
  buffer — a large tool result, or a `tools/list` from a large catalog — is
  read whole, where `readline` would raise and discard it, and a server that
  never sends a delimiter is cut off at 16 MiB rather than buffered without
  bound ([#894](https://github.com/use-agent-os/agent-os/issues/894)).
- The bundled `gmgn-wallet-score` copy-trade backtest reports `$0.00` for a
  wallet at exactly 0% return instead of a six-figure fantasy. `score.py`
  floored the wallet's per-trade return with `wallet_pct or 0.0001`, but
  `wallet_pct` is always a float, so `or` only ever fired on an exact `0.0` —
  a real break-even wallet, or a dev wallet whose `bought_cost` is 0 and whose
  ROI the API reports as 0. That 0.0001 then became the divisor in
  `copy_7d = realized_profit * (copy_pct / wallet_pct)`, so a wallet that
  realised $800 on no recorded cost was printed as a $567K copy-trade gain and
  one that lost $500 as a $567K profit — sign and magnitude both wrong, in the
  headline number the report shows the user. The floor is gone; the
  `if wallet_pct else 0.0` guard already next to it now handles a genuine zero,
  and the clamp still bounds the blow-up the surrounding comment was about
  ([#971](https://github.com/use-agent-os/agent-os/issues/971)).
- The MCP bridge clamps the arguments an MCP client supplies instead of
  forwarding them to the gateway verbatim. `events_wait` caps `timeout_ms` at
  5 minutes — applied before the deadline is computed, so the cap reaches
  `recv_event` — and `max_events` at 10,000; `conversations_list` and
  `messages_read` (and therefore the `transcript_export` tool) clamp `limit`
  into `1..5000`. These arguments were unclamped, or lower-clamped only, and
  they are chosen by a model on every call: a `timeout_ms=3_600_000` held the
  tool call for an hour, indistinguishable from a stuck gateway, and a negative
  `conversations_list` limit reached SQLite as `LIMIT -1`, which means *no*
  limit and loaded every session row. The `messages_read` ceiling is defence in
  depth — the gateway already normalises `chat.history` into `1..200`. Clamping
  is silent, so a badly chosen argument degrades instead of surfacing a tool
  error ([#685](https://github.com/use-agent-os/agent-os/issues/685)).
- Every session removal path drops the in-memory runtime state keyed by that
  session, not just `SessionManager.finish()`. `sessions.delete` (the Web UI
  "Delete Chat"), `SessionManager.cap_entries()`, `prune_stale()` and the cron
  `SessionReaper` all went straight to `storage.delete_session()`, leaving
  orphaned entries in three process-global stores — `SpawnGroupTracker`'s
  closed/woken sets, the Pilot router's per-session routing history, and the
  per-parent spawn locks. On a gateway that stays up for weeks, every deleted
  or pruned session leaked another entry with nothing to bound the growth.
  Eviction now lives in `agentos.session.runtime_state`, is idempotent, and
  runs on all of them. `sessions.delete` also cancels and drains the session's
  active and queued tasks first, so an in-flight turn handler can no longer
  write to a session whose rows are about to disappear or repopulate the state
  just evicted; `prune_stale` collects the stale keys via the new
  `SessionStorage.list_stale_session_keys()` before deleting, since the
  storage-level prune returned only a count
  ([#750](https://github.com/use-agent-os/agent-os/issues/750)).
- The legacy MCP `sse` transport follows the 2024-11-05 HTTP+SSE lifecycle
  instead of inverting it. `MCPSSEClient.connect()` POSTed the `initialize`
  request before any stream existed, sent it to a guessed `/message` path, and
  then opened a fresh `GET` per request — so a compliant server, which picks its
  own message URI and announces it in an `endpoint` event on a stream the client
  must open first, either rejected the handshake or emitted the response into a
  window with nothing listening. The client now drives `mcp.client.sse`, the
  sibling of the SDK transport the Streamable HTTP client already uses: the
  stream opens first, the advertised endpoint is resolved against the configured
  URL and is the only POST target, one receive stream serves the connection with
  responses correlated by JSON-RPC id, and `close()` cancels the reader task. An
  endpoint pointing at a different origin is refused before anything is posted,
  and both channels — the stream and the POST — dial through the same
  connect-time SSRF guard as before, which matters more now that the server
  chooses the POST target. The handshake is bounded by `tool_timeout_seconds`,
  so a server that opens the stream and never advertises an endpoint fails
  instead of hanging the caller. The unused `MCPServerConfig.message_endpoint`
  field, which no configuration surface ever set, is gone
  ([#922](https://github.com/use-agent-os/agent-os/issues/922)).
- Both SDK-backed MCP HTTP transports open and unwind their transport in a task
  the client owns. The SDK transports and `ClientSession` are built on anyio
  task groups, and an anyio cancel scope may only be exited by the task that
  entered it — but nothing closes an MCP client from the task that opened it:
  `discover_and_register` runs during boot or in an RPC handler while
  `close_active_clients` runs from gateway shutdown or a later `mcp.disconnect`.
  Closing therefore raised `RuntimeError: Attempted to exit cancel scope in a
  different task`, which `close_active_clients` swallows, leaking the stream and
  its connection for the life of the process. This was already reachable on
  `streamable_http`; the shared `MCPSessionClient` base fixes it for both
  ([#922](https://github.com/use-agent-os/agent-os/issues/922)).

### Security

- Cron webhook delivery POSTs through the connect-time SSRF guard, closing the
  DNS-rebinding TOCTOU window the fetch-tool conversion left open on this path.
  `validate_webhook_url` resolves the hostname once and clears it;
  the plain `httpx.AsyncClient` that followed resolved the same name again when
  it dialled, so a short-TTL domain could answer with a public address for the
  check and with `169.254.169.254` for the socket — handing the job id, job name
  and run summary to the cloud metadata service. Delivery now uses
  `ssrf_guarded_client(validator=validate_metadata_only_address)`, which dials
  the address it validated, on the first attempt and on every `retry_request`
  retry. The URL check stays in front of it for the legible `invalid webhook
  URL` message at add time, and the metadata-only floor keeps localhost and LAN
  hooks (n8n and friends) working. As with the fetch tools, the guard covers the
  default connection pool only: a request routed through a configured `HTTP_PROXY`
  is resolved by the proxy rather than in-process, so there is no local rebinding
  window there to close
  ([#725](https://github.com/use-agent-os/agent-os/issues/725)).
- The Telegram webhook verifies its secret token in constant time.
  `TelegramChannel._handle_webhook` compared the inbound
  `X-Telegram-Bot-Api-Secret-Token` header with `!=`, which returns as soon as
  two bytes differ; the response latency then tracks how long a prefix matched,
  letting an unauthenticated remote caller recover the configured token one
  byte at a time and post forged updates into the channel. The header now goes
  through `hmac.compare_digest` over UTF-8 bytes, with a missing header
  treated as an empty candidate rather than skipping the comparison — the same
  guarantee `gateway/auth.py` and `channels/slack.py` already give
  ([#962](https://github.com/use-agent-os/agent-os/issues/962)).
- The intent approval cache grades a delete by how destructive it is, so an
  approval never silently covers a stronger operation on the same path. Flags
  were dropped during normalisation, which made `rm /tmp/logs` and
  `rm -rf /tmp/logs` the same cache key: approving the first — a no-op on a
  directory, since plain `rm` refuses it — let the second run without a prompt,
  and `-rf` had never appeared on anything the user saw. The key now carries a
  capability set — `recursive`, `parents`, `force` — parsed from
  `-r`/`-R`/`-f`/`--recursive`/`--force` (bundles, flags after the target, the
  `--` terminator, and the abbreviations `getopt_long` accepts all handled) and
  from the Python spelling: `shutil.rmtree` is recursive, `os.removedirs` is
  recursive *and* prunes empty ancestors, `os.remove`, `os.rmdir` and
  `Path.unlink` are neither. A cached approval satisfies a retry only when its
  capability set is a superset, which keeps the module's reason for existing
  intact: every shell-to-Python paraphrase still short-circuits — `rm X` covers
  `os.remove("X")`, `rm -r X` and `rm -rf X` both cover `shutil.rmtree("X")` —
  so retries at the same destructiveness do not re-prompt. `/forget <path>`
  clears every grade for the path, not just the plain one
  ([#849](https://github.com/use-agent-os/agent-os/issues/849)).
- The bundled `robinhood-rwa-addresses` lookup pins `--rpc-url` to `http` and
  `https`, closing a local-file read. `rwa_lookup.py` passed the flag straight
  into `urllib.request.urlopen` under a blanket `# noqa: S310` — and `urlopen`
  also speaks `file:`, `ftp:` and `data:`, so `--rpc-url file:///etc/hosts`
  made the process read and parse that path. In an agent workflow the endpoint
  can be steered by model output, which turns an unchecked flag into arbitrary
  local reads. A new `validate_rpc_url()` applies the same scheme allowlist the
  bundled `http_fetch` script uses: `main()` rejects a bad scheme with a usage
  error and exit 2 before any network or filesystem work, and `_rpc_batch()`
  re-checks at the one call site that reaches `urlopen`, so no caller can route
  around it ([#968](https://github.com/use-agent-os/agent-os/issues/968)).

## [2026.9.5] - 2026-09-05

### Added

- Direct provider endpoints price from native vendor rates instead of falling
  through to the `_DEFAULT_PRICING` placeholder. Bare model ids without a vendor
  prefix (`deepseek-chat`, `deepseek-reasoner`, `gemini-2.0-flash`) and
  date-stamped snapshots (`claude-3-7-sonnet-20250219`, `gpt-4o-2024-08-06`)
  failed the `startswith` prefix scan and were billed at $3.00/$15.00 per 1M
  tokens — up to a 21x error in usage tracking and spend rollup for a cheap
  model. Direct rates for DeepSeek, Anthropic, Google Gemini and OpenAI are now
  registered alongside their prompt-cache read discounts
  (`cached_input_per_m`), snapshot suffixes are stripped before lookup, and
  candidate normalisation is provider-aware. Resolution is scoped to direct
  endpoints, so aggregator routing and the existing static table baseline are
  unchanged, and Opus keeps its tiered rates
  ([#842](https://github.com/use-agent-os/agent-os/issues/842)).

### Fixed

- `TaskRuntime` retains the cached routing envelope while a session has queued
  or running tasks, evicting it only after the final task for the session reaches
  a terminal state. This prevents proactive or follow-up sends from losing
  channel, account, recipient, and thread routing during multi-turn workflows
  ([#930](https://github.com/use-agent-os/agent-os/issues/930)).
- `SessionStorage` serializes every runtime method that can commit on the shared
  SQLite connection. Two coroutines writing concurrently could interleave inside
  a multi-statement transaction — one committing another's half-written state —
  and a mutating method that raised or was cancelled left the transaction open
  for whoever committed next. Write ownership is now held across a complete
  transaction and an open transaction is rolled back when the method exits with
  an exception, cancellation included. Migration writes stay outside the lock:
  they run sequentially during connect, before the storage instance is exposed
  ([#891](https://github.com/use-agent-os/agent-os/issues/891)).
- `JobStore.transaction()` rolls back on any `BaseException` instead of leaving
  uncommitted writes in the shared connection's buffer for a later caller to
  commit, and a task-bound reentrant write lock serializes `save`, `delete`,
  `save_execution`, `prune_runs` and `_reserve_job_for_run` so a concurrent
  writer can no longer commit incomplete batch state out from under an open
  transaction. Intermediate commits are deferred while a transaction is active
  ([#964](https://github.com/use-agent-os/agent-os/issues/964)).
- `SessionWriteLock` evicts a session's entry on `release()` when no acquirer is
  queued behind it. `_locks` never removed anything, so a long-running gateway
  retained one `asyncio.Lock` per unique session key for the life of the
  process; the dict is now bounded by currently active keys rather than every
  key ever seen. Entries with queued waiters are kept so lock handoff is
  unaffected ([#966](https://github.com/use-agent-os/agent-os/issues/966)).
- Auto Pilot falls back across the configured router tiers when a model times
  out or returns a pre-content error, instead of retrying the same dead endpoint
  three times and freezing the turn for roughly six minutes. Transport timeouts
  are classified apart from transient blips, the timeout retry is capped at one,
  a `provider_timeout_retry` warning is emitted, the fallback chain is derived
  from the active router tiers, and the terminal error now names the `/c0`,
  `/c2` and `/auto` escapes
  ([#860](https://github.com/use-agent-os/agent-os/issues/860)).
- The session FTS query sanitizer keeps non-ASCII letters. `[^a-zA-Z0-9\s]`
  stripped every accented Latin, CJK, Cyrillic, Vietnamese and Arabic character
  before the query reached FTS5, so `café déploiement` searched for
  `"caf" "d" "ploiement"` and `中文 报告` searched for nothing at all — while the
  transcripts themselves were indexed correctly. The pattern is now the
  Unicode-aware `[^\w\s]`, which still strips FTS5 operators
  ([#903](https://github.com/use-agent-os/agent-os/issues/903)).
- The Discord adapter no longer cancels itself while reconnecting. When
  `_heartbeat_loop()` detected a missed ACK and drove a reconnect,
  `_do_reconnect()` unconditionally cancelled `self._heartbeat_task` — the very
  task it was running inside — so the coroutine died at the next `await` during
  socket cleanup, before a new WebSocket or a replacement heartbeat task
  existed. The cancel is now skipped when the heartbeat task is
  `asyncio.current_task()`; externally initiated reconnects and adapter
  shutdown still cancel it
  ([#882](https://github.com/use-agent-os/agent-os/issues/882)).
- `list_dir` survives a broken symlink. A dangling link is not a directory, so
  the size lookup fell through to `entry.stat()`, which follows the link and
  raised an unhandled `FileNotFoundError` that took down the whole listing. The
  size query now falls back to `entry.lstat().st_size`, or `0`, on `OSError`
  ([#844](https://github.com/use-agent-os/agent-os/issues/844)).
- `agentos cost --export <path>` creates missing parent directories instead of
  raising `FileNotFoundError`, matching what `render_savings_pdf` already did.
  Both the JSON and CSV branches are covered
  ([#846](https://github.com/use-agent-os/agent-os/issues/846)).
- The gateway debounce buffer is capped at 50 coalesced messages per
  `session_key` and flushes immediately on reaching the cap, rather than
  accumulating without bound. The cap-triggered flush retains its delivery task
  and drains it on shutdown
  ([#796](https://github.com/use-agent-os/agent-os/issues/796)).
- Named artifact delivery falls back to a valid filename leaf. When an
  artifact's metadata carried an empty, whitespace, root or dot-relative target
  (`""`, `"   "`, `"/"`, `"."`, `".."`), `Path(filename).name` resolved to `""`
  and the delivery target became the temporary directory itself — the hardlink
  failed with `FileExistsError` and the `shutil.copy2` fallback handed
  `send_file` a directory path. The leaf is now sanitized, falling back to the
  source name or `artifact`
  ([#742](https://github.com/use-agent-os/agent-os/issues/742)).
- `robinhood-chain-stocks` withholds price and holding value for a contract it
  has already disproven. When `uiMultiplier()` reverted — `isStockToken: false`,
  which `SKILL.md` documents as "not a Stock Token, do not hand over the
  address" — an impersonator reusing a listed ticker still had the real
  company's live Chainlink feed attached to it, and `holding.valueUsd`
  calculated from it, lending a proven fake the credibility of a real price.
  Price and USD holding value are now withheld with a `readErrors` explanation;
  `isStockToken: null` still resolves a price, because an unreachable RPC node
  is not proof of fakery
  ([#866](https://github.com/use-agent-os/agent-os/issues/866)).

### Security

- `code_exec` detects destructive calls through the AST, not just the regex
  fast path. `_check_code_destructive` matched shallow patterns only, so
  reflection and dynamic-import constructs reached the host filesystem without
  passing the approval gate: `getattr(os, "rem" + "ove")(path)`,
  `__import__("os").remove(path)`, `importlib.import_module("os").remove(path)`,
  `exec`/`eval` of a destructive string, `from os import *`, aliased imports and
  aliased functions. A visitor now runs whenever the regex does not match,
  resolving statically computable strings (constants, concatenations, f-string
  values), tracking imports and aliases for `os`, `shutil`, `pathlib`,
  `subprocess` and `importlib`, and flagging dynamic `getattr` and `__import__`
  targets. The layer is additive — existing pattern coverage is unchanged
  ([#848](https://github.com/use-agent-os/agent-os/issues/848)).

## [2026.9.4] - 2026-09-04

### Fixed

- `agentos config set skills.config.<skill>.<key>` persists again. `_set_key`
  only overwrote keys already present in `to_toml_dict()`, and an empty
  `skills.config` is omitted there for rollback compatibility, so the documented
  command could never create the map. Missing intermediate dicts are now created
  under `skills.config` only, and unknown keys outside that map stay rejected.
  The no-`--config` path stopped lying too: it printed a fabricated
  `AGENTOS_GATEWAY_` export and exited 0 for keys that do not bind — including
  `gateway.port` and every `skills.config.*` key — so a user followed the hint
  and set an environment variable that nothing reads. Keys are validated against
  the model first, and the free-form `skills.config` map, which has no env
  binding, is refused outright
  ([#834](https://github.com/use-agent-os/agent-os/issues/834)).
- `load_entries` skips malformed lines in the decisions JSONL instead of raising
  on the first one. The file is append-only and written once per turn, so a
  SIGKILL mid-turn, an OOM or a disk-full error can leave a truncated line
  behind — and `load_entries` is the shared reader for cost-savings reports,
  session export and pipeline replay, all of which died together. The realistic
  corruption is not a bad string but a wrong-shape payload, which surfaces as
  `ValueError`/`TypeError` out of `_filter_payload` rather than
  `JSONDecodeError`, so all of them are caught. Skips are accounted for: one
  debug event per line with path, line number and error class, and one warning
  with the totals at the end, so a partial report announces itself instead of
  quietly under-reporting. This matches the tolerance
  `decision_log_aggregate.parse_log_line` already had, so the two readers of the
  same file now agree on what is fatal
  ([#812](https://github.com/use-agent-os/agent-os/issues/812)).
- An MCP client disconnecting no longer takes another client's tool with it.
  When two servers registered the same tool name, disconnect unregistered the
  name unconditionally, so the surviving client's tool vanished from the
  registry. Each active client's exact registry spec and handler are tracked; a
  colliding tool is unregistered only when the disconnecting client owns the
  active handler, and otherwise the most recently registered handler from a
  still-active client is restored
  ([#801](https://github.com/use-agent-os/agent-os/issues/801)).
- `background_process` output is capped at 1,000,000 retained characters per
  session, evicting older chunks so the most recent tail survives. Draining
  continues past the cap, so a noisy subprocess cannot block on a full pipe, and
  the retained character count and truncation state are exposed in the process
  session and log payloads
  ([#803](https://github.com/use-agent-os/agent-os/issues/803)).
- Provider credit exhaustion is classified as `INSUFFICIENT_CREDITS` rather than
  a transient fault. OpenAI returns `insufficient_quota` with HTTP 429, which
  read as `RATE_LIMITED` and tripped the circuit breaker for a billing fault no
  cooldown can heal; Anthropic returns `billing_error` with HTTP 402, which read
  as `UNKNOWN` and carried no recovery hint. A cross-provider
  `_is_insufficient_credits()` check runs before the status-code branch, so the
  raw code and message win over the ambiguous 429
  ([#777](https://github.com/use-agent-os/agent-os/issues/777)).
- CLI JSON output survives a non-UTF-8 terminal encoding.
  `json.dumps(..., ensure_ascii=False)` emits raw non-ASCII, and on a Windows
  code page (cp1252, cp437) `sys.stdout.write` raised `UnicodeEncodeError`.
  `_write_json_text` writes UTF-8 bytes to the underlying binary buffer when one
  exists — lossless, so the JSON contract holds for pipes and files — and falls
  back to the text layer with `errors="backslashreplace"`, which keeps the data
  as round-trippable `\uXXXX` escapes instead of destroying an em dash into `?`
  ([#764](https://github.com/use-agent-os/agent-os/issues/764)).
- Memory-write refresh callbacks reach the running turn.
  `build_turn_runner_from_services` never populated `svc._turn_runner_ref`, so
  `_on_memory_write` had nothing to call and `refresh_memory_snapshot(agent_id)`
  never ran on the active `TurnRunner`
  ([#761](https://github.com/use-agent-os/agent-os/issues/761)).
- `apply_patch` records `UpdateFile` in `ctx.workspace_file_writes`. Only
  `AddFile` was recorded, so a patch that edited an existing file left the
  engine's auto-publish path with nothing to publish, even though `UpdateFile`
  is a peer of `AddFile` everywhere else in the module. The parser also accepts
  the optional line counts in a standard `@@ -a,b +c,d @@` hunk header
  ([#753](https://github.com/use-agent-os/agent-os/issues/753)).
- `parse_version()` understands a bare `.dev` suffix and sorts dev
  pre-releases per PEP 440. There was a fallback defaulting a bare `.post` to
  `0` but none for `.dev`, so `2026.7.18.dev` parsed with `dev = None`, fell
  through to the final-release phase and compared equal to `2026.7.18` —
  suppressing the `is_newer()` update notice for every development install
  ([#740](https://github.com/use-agent-os/agent-os/issues/740)).
- Email is marked seen after the message is converted, not before, so a failure
  mid-conversion leaves the message unread and eligible for the next poll
  ([#719](https://github.com/use-agent-os/agent-os/issues/719)).
- `robinhood-chain-stocks` handles a non-dict RPC error payload. `_eth_call`
  assumed `error` was a mapping and crashed when a node returned a plain string
  ([#815](https://github.com/use-agent-os/agent-os/issues/815)).
- `gmgn-wallet-score` prints usage instead of crashing. `score.py` indexed
  `sys.argv[1]` and `sys.argv[2]` unguarded, so running it with too few
  arguments raised an unhandled `IndexError`; it now validates argument count,
  exits 2 with usage on stderr, and answers `-h`/`--help` with exit 0
  ([#819](https://github.com/use-agent-os/agent-os/issues/819)).
- Frontend line endings are normalised so Prettier stops failing on Windows
  checkouts. `.gitattributes` marks frontend sources `text=auto` — not a blanket
  `eol=lf`, which would have flagged PNG, webp and woff2 assets as text and
  corrupted them — and Prettier is configured with `endOfLine: "auto"`
  ([#825](https://github.com/use-agent-os/agent-os/issues/825)).

### Security

- Invisible Unicode characters are normalised before intent-phrase matching. A
  soft hyphen, word joiner, zero-width space or bidi isolator placed between two
  words split the intent-phrase regexes, so a prompt-injection payload evaded
  the guard entirely in both report and enforce mode. `classify_injection` now
  normalises invisible codepoints to a space before matching the non-invisible
  patterns, while `invisible_char` is still matched against the original text so
  the smuggling technique itself is reported rather than erased
  ([#690](https://github.com/use-agent-os/agent-os/issues/690)).
- Search results carry their provider origin, so text returned by a search
  backend is attributable when the injection guard inspects it
  ([#688](https://github.com/use-agent-os/agent-os/issues/688)).
- Per-IP rate limiting covers the Control UI API subtree.
  `RateLimitMiddleware._is_ui_path()` exempted the entire Control UI prefix,
  including everything mounted under `{base_path}/api/*`, so
  `/control/api/sessions`, `/control/api/chat` and `/control/api/config` took
  unlimited unauthenticated requests. It now mirrors the check
  `AuthMiddleware._is_ui_path()` already had
  ([#748](https://github.com/use-agent-os/agent-os/issues/748)).
- `send_file` checks file size before reading. Every channel adapter opened or
  read the file first, so a large attachment meant memory exhaustion — the
  email adapter base64-expands the whole payload in memory — or a long upload
  that ended in an API rejection. `check_channel_file_size` stats the file up
  front against each service's real ceiling (Discord 10 MB, Telegram 50 MB,
  email 25 MB) and raises with the limit named
  ([#683](https://github.com/use-agent-os/agent-os/issues/683)).
- `robinhood-chain-stocks` rejects a non-`http(s)` `--rpc-url`. The URL reached
  the HTTP layer unvalidated, so a `file://` URL turned an RPC call into a local
  file read; empty URLs and a bare `http://` are refused as well
  ([#816](https://github.com/use-agent-os/agent-os/issues/816)).

## [2026.9.3] - 2026-09-03

### Added

- **Inline card grids in Web chat** — a second AgentOS-native artifact mime,
  `application/vnd.agentos.cards+json`, alongside the existing chart one. A
  skill publishes a JSON payload and the transcript renders a responsive grid of
  record cards, each with an optional logo, a colour-coded status badge, and
  per-field copy buttons — instead of a download chip.

  This is the shape a markdown table handles badly: a 42-character contract
  address forces the table into a horizontal scroll, while a card gives the
  address its own line next to a copy button. `badgeTone` accepts
  `positive`/`warning`/`danger`/`neutral` and falls back to `neutral` for
  anything else, so a skill can introduce a new status without waiting on a
  frontend release. At most 24 cards render and the remainder are counted and
  reported under the grid rather than dropped silently.

  Every payload string reaches the DOM through `textContent`, never
  `innerHTML`, and `logo` is restricted to `http(s)` URLs — card fields carry
  on-chain metadata, which is attacker-controlled on a permissionless chain.

  `robinhood-rwa-addresses` is the first consumer: `scripts/rwa_cards.py` reads
  the lookup's JSON on stdin and emits the artifact, so an address answer in the
  Web UI arrives as a grid with the verification badge attached to each result.
  `docs/artifacts-and-media.md` documents the payload.

- **Skills publish their own artifacts.** `exec_command` now honours a
  `publish_artifact path=<file> mime=application/vnd.agentos.<x>+json` marker on
  a command's own output, so a skill that writes a chart or card payload gets it
  rendered without the model deciding to publish it. Live-testing the card
  renderer produced the same outcome seven times across two models: the script
  ran, the payload was written, and the answer came back as a hand-written
  markdown table with the artifact stranded in the workspace — a render that
  only happens when the model feels like it is not a contract.

  Only the `application/vnd.agentos.` family auto-publishes, so ordinary command
  output cannot push a workspace file at the user; a plain file still needs a
  deliberate `publish_artifact` call. The marker must own its line, so prose
  mentioning it is inert; at most four publish per command, with the overflow
  reported rather than dropped; and `publish_artifact`'s workspace containment
  is unchanged. The whole path is best-effort — a shell command never fails, and
  never loses its output, because a publish did not work out. This also fixes
  the existing `gmgn-token` and `gmgn-market` chart artifacts, which had the
  same failure mode. Both Robinhood skills now write their card payload on every
  run (`<SYMBOL>.cards.json`, marker on stderr so stdout stays pure JSON,
  `--no-cards` to opt out), and `robinhood-chain-stocks` gains
  `scripts/chain_cards.py`.

- Cards identify their subject with a locally drawn ticker monogram. The card
  grid has a logo slot, but the console's CSP is
  `img-src 'self' data: https://raw.githubusercontent.com`, so a token-list CDN
  image is blocked outright and the card was quietly dropping the broken `img`
  and showing nothing. Widening the CSP would also tell that CDN which tickers a
  user is researching, from their IP — a real leak on a finance surface, for
  decoration. The monogram needs no request and no trademarked artwork; the
  `logo` img is still attached and still takes over, but only on a real `load`,
  so an `error` now leaves the monogram standing instead of an empty slot.

### Fixed

- Telegram Bot API calls now retry `ConnectTimeout` and `PoolTimeout` alongside
  `ConnectError`. All three happen before any request bytes reach Telegram — a
  DNS/TLS handshake that never completed, or a wait for a pooled connection —
  but the two timeouts are `TimeoutException` siblings of `ConnectError` rather
  than subclasses, so `TelegramChannel._api()` dropped them into its generic
  `RequestError` branch and raised on the very first attempt with zero retries.
  `ReadTimeout` stays out of the retry path on purpose: by then the request is
  in flight, and re-sending a `getUpdates` long poll would double-poll it.
  ([#651](https://github.com/use-agent-os/agent-os/issues/651))
- **`robinhood-rwa-addresses` now verifies every address against Robinhood
  Chain instead of trusting the token index.** The skill decided what counted
  as a genuine Stock Token from a name suffix in CoinGecko's list, which was
  wrong in both directions. CoinGecko caps `name` at 60 characters, so long
  listings lost the "• Robinhood Token" marker mid-word and were dropped
  entirely — `--query IBM` returned no matches at all, as did VTI, XLK, CTSH
  and CRDO. In the other direction, 47 of the 238 entries the skill reported as
  verified Stock Tokens (JPM, MCD, DIS, UBER, ABNB, PYPL and others) have **no
  contract deployed at the advertised address**; the skill handed them out as
  usable addresses, and funds sent to one would be unrecoverable.

  Discovery still ranks candidates from the token list, but the answer is now
  settled on chain: every genuine Stock Token is a proxy pointing at Robinhood's
  shared EIP-1967 beacon `0xe10b6f6b275de231345c20d14ab812db62151b00`, which a
  permissionless impersonator cannot forge. One batched JSON-RPC round-trip
  (`https://rpc.mainnet.chain.robinhood.com`, no key, ~0.5s) classifies each
  match as `verified`, `not-deployed`, `not-a-stock-token`, or `unverified`,
  and a top-level `warning` carries the caveat. Undeployed listings are still
  returned — silently dropping them reads as "the skill is broken" — but are
  flagged and never presented as usable addresses.

  Following `robinhood-chain-stocks`, an unreachable node yields `unverified`
  rather than a negative verdict: a network fault is never reported as evidence
  that a token is fake. `--no-verify` skips the check explicitly and says so in
  its own wording, and `--rpc-url` points at an alternate node. The name-suffix
  match is retained only as the offline fallback, now tolerant of truncation.

- TaskRuntime queue depth gauge (`agentos_queue_depth`) now decrements when
  tasks leave the pending queue, instead of staying stuck at the peak enqueue
  value (#668).
- The sensitive-path hard block now refuses destructive intents that target
  the filesystem root. `rm -rf /` carries no sensitive *prefix*, so the
  denylist never matched it and a whole-host wipe fell through to the ordinary
  approval flow — which `/elevated bypass` skips outright. Every spelling that
  resolves to or sweeps the top level is covered: `/`, `//`, `/.`, `/..`,
  `/*`, `/*/*`, `/**`, `/?*`, `/.*` and `/[a-z]*`. Globs that name a subset
  (`/tmp*`) are untouched, and root counts as sensitive only in the
  delete-intent scan — reading or listing `/` stays ordinary work (#563).
- The image tool now reports a redirect that carries no `Location` header
  instead of the confusing failure it caused downstream. `_fetch_image_url`
  follows redirects itself so every hop is re-validated against the SSRF guard;
  a 3xx with no `Location` closed the response and fell out of the loop, so the
  failure surfaced as httpx's generic `Failed to fetch image from URL: Redirect
  response '302 Found' for url ...` (or a `StreamClosed` from reading the body
  that had just been closed, depending on the httpx version) rather than the
  dead-end hop that actually broke. It now raises `Redirect response from <url>
  missing Location header`, naming the URL that returned it.
- Channel HTTP retries now cover every transient timeout, survive an
  HTTP-date `Retry-After`, and hand back an exhausted rate limit.
  `retry_request` caught `(ConnectError, ReadTimeout)`, but `ConnectTimeout`,
  `WriteTimeout` and `PoolTimeout` descend from `TimeoutException` — a sibling
  of `ConnectError` under `TransportError` — so a DNS, TLS-handshake, upload or
  connection-pool timeout on any Slack/Discord/Telegram/webhook call escaped
  the backoff and crashed the caller on the first stall; the clause is now
  `(ConnectError, TimeoutException)`. `Retry-After` was parsed with a bare
  `float()`, so the HTTP-date form RFC 7231 §7.1.3 permits turned a rate limit
  into a `ValueError` inside the retry loop: the header is now resolved as
  delay-seconds or HTTP-date, falls back to the computed backoff when it is
  unparseable, non-finite, negative or already past, and is clamped to 300s so
  a provider cannot park a send for hours. The 429 branch also gained the
  `attempt < max_retries` guard the 5xx branch already had, so an exhausted
  rate limit returns the response — status, headers and provider error body
  intact — instead of sleeping once more and raising a bare
  `RuntimeError("retry_request exhausted")` (#642, #599).
- The email channel can poll an IMAP folder whose name contains spaces.
  `imap_folder` was handed to `imaplib` verbatim, and `imaplib` does not quote
  mailbox arguments, so a folder such as `Sent Items` — ordinary on
  Exchange/Outlook — went on the wire as two tokens and every poll failed with
  an opaque `BAD [CLIENTBUG] Invalid syntax`. The name is now emitted as an
  RFC 3501 quoted-string, escaping `\` and `"`, and a name carrying a control
  character (a CR or LF would have ended the command line and run its tail as a
  second IMAP command) is refused at channel start instead of at poll time.
- `SubscriptionManager._message_subs` now removes empty sets on
  unsubscription and connection teardown, preventing a slow memory leak
  on long-running gateways (#609).
- An email reply no longer drops the thread root when the inbound message
  carries no `References` header. `_merge_references` read only `References`,
  so for the second message of a thread — where most mail clients send
  `In-Reply-To` alone — the parent id was discarded and the outgoing reply
  referenced only itself, breaking the conversation apart in Gmail, Outlook and
  Thunderbird. The chain now falls back to `In-Reply-To` when `References` is
  absent, per RFC 5322 3.6.4. Both threading headers are now read by one
  parser that drops comments and accepts ids with or without angle brackets,
  and `thread_key_for` shares it, so the thread cache key and the reference
  chain can no longer disagree about which message is the root (#620).
- The Environment view's path strip shortens Windows paths again. `shortPath`
  split on `/` only, so a gateway-reported `C:\Users\<name>\.agentos\.env` counted
  as a single segment and was rendered untrimmed, overflowing the header strip
  it was written to keep short. Backslashes are normalised before splitting, so
  Windows and mixed-separator paths trim to their last two segments like POSIX
  ones do.
- Provider content-moderation blocks are classified as `POLICY_REFUSAL` again
  instead of falling through to `BAD_REQUEST`/`UNKNOWN`. `_is_policy_refusal()`
  held only generic phrasing, so the wording providers actually emit went
  unmatched: Azure OpenAI's canonical *"triggering Azure OpenAI's content
  management policy"* does not contain the adjacent words "content policy", the
  OpenAI/Azure `content_filter` code and `finish_reason` matched nothing, and
  Gemini's "blocked by safety" is not "safety policy". Since a refusal and a
  malformed request map to different recovery actions, the misclassification
  sent real policy blocks down the wrong path. Added `content_filter`,
  `content filter`, `responsible_ai_policy`, `content management policy` and
  `blocked by safety` (#629).

- Cron schedules that restrict both day-of-month and day-of-week now follow the
  POSIX OR rule instead of ANDing the two fields. `0 0 1,15 * 5` means "the 1st,
  the 15th, or any Friday" — as it does in cron, croniter, and every scheduler
  users compare against — where AgentOS previously required a date to be both a
  1st/15th *and* a Friday, silently killing such schedules for virtually the
  whole month. `CronField` now records whether the field was written as a bare
  `*`, since expanding `*` to the full value set made it indistinguishable from
  an explicit `1-31`/`0-6` at match time and the rule applies only when neither
  day field is a wildcard. Schedules with a wildcard in either day field are
  unchanged. This also restores parity with the cron panel in the web UI, whose
  "next runs" preview (`frontend/src/views/cron/logic.ts`) has always applied
  the OR rule — so the times it showed disagreed with when the job actually
  fired. ([#660](https://github.com/use-agent-os/agent-os/issues/660))
- `MemorySyncManager` retries a file whose indexing failed instead of losing it
  until the next edit. `_do_file_sync()` replaced `_mtimes` with the fresh scan
  *before* the index loop ran, so by the time `store.index_file()` raised, the
  failing path was already recorded as seen — the next watcher tick compared
  equal, the path never entered `changes`, and the retry its docstring promised
  never happened. A transient store error (SQLite lock, provider timeout) on
  `MEMORY.md` therefore left searches running against a stale or missing index
  for that file until it was modified again or the process restarted. Index
  failures now come back from `_do_file_sync()` alongside the existing delete
  failures and are re-enqueued into `_pending_changes`, keeping the manager
  dirty until a retry succeeds. The initial `start()` pass re-enqueues too,
  where `_mtimes` is empty and the watcher diff could never have recovered the
  path (#638).

- `OtlpTraceSink.flush()` is serialized by the `_flush_lock` it always
  declared but never acquired. Concurrent flushes — a `write()` batch trigger
  racing the periodic flush task — could post to the OTLP collector
  simultaneously, delivering spans out of order and, when a post failed,
  re-queueing the same events twice so they were duplicated in the queue. The
  lock is now held across the drain-post-requeue cycle, with an empty-queue
  fast path before it so the uncontended case stays allocation-free
  ([#672](https://github.com/use-agent-os/agent-os/issues/672)).
- `agentos sessions export` derives its default filename through
  `_safe_archive_part` instead of only replacing `:`. A session id is
  gateway-supplied text, and every character outside `[A-Za-z0-9_.-]` — a `/`
  or a `..` segment among them — reached `Path()` untouched, so the export
  could be written outside the directory the command was run in. The shared
  helper also now strips leading and trailing dots, so an id that sanitizes to
  `..` can no longer name the parent directory
  ([#678](https://github.com/use-agent-os/agent-os/issues/678)).
- HTTP chat errors name the provider that actually failed.
  `_provider_display_name` mapped only a handful of kinds, so Azure, Bailian,
  Mistral, Groq, SiliconFlow, AIHubMix, MiniMax, BytePlus, Bankr, vLLM,
  LM Studio and OVMS all surfaced as a generic "Provider" in the message the
  user reads.

### Security

- The strict SSRF fetch guard now enforces the cloud-metadata floor directly
  instead of inferring it from the private/link-local ranges. `ssrf.py` keeps a
  shared `_METADATA_ADDRESSES` set described as the non-negotiable floor, but
  only the permissive guard (`assert_not_metadata_endpoint`, used by
  `http_request`) consulted it. The stricter `assert_address_allowed_for_fetch`
  — used by `web_fetch`, the media image fetch, browser navigation and
  skill-dependency downloads — derived its coverage from `is_private` /
  `is_loopback` / `is_link_local` / `is_reserved` instead.

  That left the two guards inverted for one address. Alibaba Cloud's
  `100.100.100.200` sits in CGNAT space (`100.64.0.0/10`), which Python
  classifies as none of those and which no hard-blocked network covers, so the
  *strict* guard allowed it while the *permissive* one blocked it. On an
  Alibaba ECS deployment a URL the agent could be steered to fetch — directly,
  or by prompt injection from page content it reads — returned the instance RAM
  role credentials into the transcript. The connect-time guard shares the same
  predicate, so DNS-delivered and redirect-hop variants were equally unguarded.

  The metadata hostname check (`metadata.google.internal` and friends) now runs
  in `validate_http_url_for_fetch` too, so a resolver answering those names
  cannot launder the request through a public-looking address. Fetch policy is
  a strict superset of the metadata-only policy again, and a parametrized test
  asserts that for every entry in the shared set — the invariant that was
  missing, rather than the single address that happened to break it.

- The MCP SSE and Streamable HTTP transports now connect through the same
  SSRF guard as the built-in HTTP tools. Both built a bare `httpx.AsyncClient`
  from `MCPServerConfig.url` with no validation at all, so an MCP server entry
  pointed at `169.254.169.254` reached the cloud metadata endpoint and its
  instance credentials.

  The policy is `validate_metadata_only_address` — the floor `http_request`
  takes — not the full `validate_http_url_for_fetch`: `http://localhost:PORT/mcp`
  and LAN-hosted MCP servers are the normal, intended configuration, and the
  stricter policy rejects loopback and private ranges. The guard is installed as
  a connect-time network backend (`ssrf_guarded_client`) rather than run once
  against the URL text, so the address that gets validated is the address that
  gets dialed: checking the URL and then handing it to a plain client leaves
  httpx to resolve the hostname a second time, which a short-TTL DNS-rebinding
  name can answer differently. Non-`http(s)` server URLs are now rejected up
  front. ([#662](https://github.com/use-agent-os/agent-os/issues/662))

- Slack webhooks are rejected when no signing secret is configured, instead of
  being ingested. `_handle_webhook` logged a warning and carried on:
  `event_callback` payloads were ingested and slash commands were enqueued, so
  any unauthenticated POST to the Events API endpoint could inject messages and
  commands into a session — only interactive form payloads were turned away.
  The handler now fails closed. Without a signing secret it still answers the
  `url_verification` handshake — that only echoes a challenge and has no side
  effects, so an operator can pass Slack's endpoint check while wiring the
  secret up — and returns 401 for everything else
  ([#674](https://github.com/use-agent-os/agent-os/issues/674)).
- Slack request signatures are verified against the raw request bytes. The
  base string was assembled as text (`f"v0:{timestamp}:{body.decode()}"`) and
  re-encoded, so any body whose bytes do not survive a UTF-8 decode/encode
  round-trip — and any body that fails to decode at all, which raises inside
  the verifier — was checked against a different byte sequence than the one
  Slack signed. The HMAC is now computed over `b"v0:" + timestamp + b":" +
  body` with the body never decoded
  ([#680](https://github.com/use-agent-os/agent-os/issues/680)).

## [2026.9.2] - 2026-09-02

### Added

- **Surplus Intelligence** (`surplus`) as a runtime provider — a two-sided
  marketplace that routes each request to the cheapest healthy seller. It is
  configured like any other OpenAI-compatible provider with a buyer API key
  (`SURPLUS_API_KEY`, `inf_…`) against
  `https://api.surplusintelligence.ai/v1`; the x402/USDC and MPP per-request
  payment protocols it also offers are deliberately not wired up, so nothing
  crypto-related enters the dependency tree.

  Its model catalog is public and unauthenticated, and follows OpenRouter's
  shape rather than the flatter gateway one — rates are USD *per token*, and an
  extra `supported_features` array names `vision`/`reasoning`/`tools` directly.
  Because marketplace prices move with seller competition, cost estimates come
  from that live catalog instead of a static table: the boot fetch doubles as
  the price seed and refreshes on its own TTL, with a bounded negative cache
  when it is unreachable. `AGENTOS_SURPLUS_LIVE_PRICING=0` pins estimates to
  the static table.

  Ships a `surplus` router tier profile (`deepseek-v4-flash`, `gpt-5.6-luna`,
  `glm-5.3`, `claude-opus-5`, image `glm-5.3-flash`). Without one the router
  would silently fall back to the OpenRouter tier table, whose namespaced ids
  (`openai/gpt-5.6-luna`) this marketplace does not serve. The image tier is
  `glm-5.3-flash` rather than OpenCAP's `minimax-m3`: Surplus publishes
  `minimax-m3` without vision.

- Two GMGN wallet skills the earlier vendoring pass left behind:
  `gmgn-wallet-analysis` (a copy-trade dossier on one wallet — four pass/fail
  gates, what it holds and buys now, its copy window in seconds, and a size cap)
  and `gmgn-wallet-score` (track record, copy-tradeability with a
  latency/slippage/gas backtest, and developer reputation for wallets that
  mostly launch tokens). Both answer "should I follow this trader", which the
  bundled set could previously only support with raw `gmgn-portfolio` fields.
  Upstream's `gmgn-wallet-score` frontmatter is not valid YAML — an unquoted
  `: ` inside `description` — so its description is folded into a block scalar
  here; without that the loader drops the skill silently.
- New bundled skill `robinhood-chain-stocks`: reads tokenized-stock state
  directly from Robinhood Chain (chainId 4663) over JSON-RPC — Chainlink USD
  price, the ERC-8056 `uiMultiplier()` corporate-action ratio, `oraclePaused()`,
  total supply, and wallet balances with their USD value. Read-only by
  construction: it issues only `eth_call` and never signs, sends, or holds a
  key. Feed addresses are resolved from Chainlink's reference-data directory
  rather than hardcoded, resolved from the ticker the contract reports so an
  address-only lookup still finds its price. Prices carry `ageSeconds` and a
  `stale` flag (past the feed's heartbeat, or oracle paused) so a market-closed
  quote is not read as the current price, and a non-positive feed answer is
  reported as unusable instead of `$0`. Authenticity is reported three ways —
  verified, disproven by a revert, or unverified because the node was
  unreachable — so a network fault is never presented as proof that a genuine
  listing is fake.

- `agentos cost savings` reports what the Pilot Router actually saved. Every
  turn already wrote `SavingsTelemetry` to `~/.agentos/logs/decisions-*.jsonl`
  and nothing read it back; the existing reports covered routing quality and
  feature-extraction latency, not dollars. The command rolls that telemetry up
  into a summary and a per-route breakdown with `--json`, `--csv`,
  `--start-date` / `--end-date`, `--log-dir`, and `--pdf` for a branded
  one-page report. It reads the decision log directly, so it works with the
  gateway stopped.

  The figure is a floor, and the report says so on the page. Despite its name,
  `routing_savings_usd_estimated_vs_baseline` is not measured against the
  sibling `baseline_model` field: it is the input-price delta between the
  routed model and the most expensive model configured in `[router.tiers]`,
  times input tokens, clamped at zero. So the column is labelled `Requested`,
  the comparison is named as the top tier, and only input tokens are priced —
  tool-result projection, short-reply enforcement, prompt-cache hits and
  thinking mode are all excluded so the number stays attributable to the
  router (#788).

### Changed

- The default skills-prompt budget (`skills.max_skills_prompt_chars`) rises from
  24,000 to 26,000 characters. The shipped skill set's own descriptions had grown
  past the old ceiling, which would have dropped full-mode installs to a
  narrower render; the budget is a cap, so installs that were already under it
  send no more than before. Configs that set the value themselves are untouched.
- OpenCAP's router tier defaults track OpenCAP's own catalog again. `c2` moves
  from `glm-5.2` to `glm-5.3` (1.31M context, published by the gateway since the
  last update), and the profile is declared in its own table instead of being
  cloned from the Bankr profile with the provider string swapped — the two
  gateways publish overlapping but different catalogs, so cloning made OpenCAP
  silently inherit Bankr's release cadence. `c0` (`deepseek-v4-flash`), `c1`
  (`gpt-5.6-luna`), `c3` (`claude-opus-5`) and the image route (`minimax-m3`)
  are unchanged; each is still the newest of its family the gateway serves.
- Five models OpenCAP now publishes are declared in the model registry:
  `glm-5.3`, `glm-5.3-flash`, `grok-4.6`, `kimi-k3` and `muse-spark-1.2`. They
  carry published context windows, output caps and vendor rack rates, so an
  offline estimate for them no longer falls through to the generic $3/$15
  default. OpenCAP's live catalog remains canonical for its own pricing.
- The Ollama "model not found" branch of `classify_provider_error` now spells
  out its grouping as `"model not found" in text or ("pull" in text and "model"
  in text)`. The behaviour is unchanged — `and` already bound tighter than `or`
  — but the intent no longer rests on implicit precedence, and the branch is
  now covered by tests (#582).

### Fixed

- The email channel no longer honours an off-allowlist `Reply-To`. The From
  address was checked against the fail-closed `allowed_senders` list, but the
  `Reply-To` header — equally attacker-controlled on an admitted message — was
  taken verbatim as the reply target, so an allowlisted sender could redirect
  the agent's answer, tool output included, to any mailbox. `Reply-To` is now
  run through the same allowlist and falls back to the From address when it is
  off-list, rather than the whole message being rejected. The reply target is
  re-checked when the outbound reply is built, so a stale or tampered thread
  cache cannot reintroduce an off-list recipient.
- A `thinking_level` set on an OpenCAP GLM tier is no longer silently dropped.
  The gateway capability gate reported `supports_reasoning=False` for every
  model except DeepSeek V4, so the `c2` default's declared `thinking_level`
  never reached the wire even though GLM 5.x reasons by default and streams
  `reasoning_content`. GLM ids on OpenCAP now resolve Z.ai's
  `{"thinking": {"type": ...}}` switch, verified live in both positions. Scoped
  to OpenCAP; the Bankr gateway is a separate deployment and keeps its previous
  behavior.
- The offline vision fallback recognizes `gpt-5.6-*`, `glm-5.3-flash` and
  `muse-spark-*` as image-capable. Previously, if the catalog fetch failed, the
  `c1` default was reported as text-only and image turns had nowhere to route.
- `upsert_llm_provider` now validates an operator-supplied provider `base_url`
  before it is persisted or handed to the httpx client. The RPC
  (`onboarding.provider.configure`) and `agentos providers configure` accepted
  any string, so a caller could point every completion request — carrying the
  provider `Authorization` header — at a cloud metadata service, an internal
  host, or an attacker's server, or hand a `file://` URL to httpx. The value
  must now be an absolute http(s) URL and may not be a cloud metadata endpoint
  or a private / link-local / reserved IP — including the `inet_aton` spellings
  (`http://2852039166/`) that reach the metadata service without looking like
  an address. Loopback stays allowed for local model servers, and a `base_url`
  that is already persisted (a saved profile, a provider default, or the value
  the onboarding import path replays) is not re-validated (#551).

- `robinhood-rwa-addresses` no longer answers a company question with a
  community token that impersonates it. Robinhood Chain is permissionless and
  the public token list carries both kinds: two entries are named "GameStop"
  with symbol `GME`, and the lookup stripped the `• Robinhood Token` suffix —
  the only thing telling them apart — before ranking, so which address came
  back was down to list order. Asking for `NET` returned the "NetNet" community
  token above Cloudflare. The lookup now matches Stock Tokens only (opt back in
  with `--include-community`, where real listings still rank first), tags every
  match with `isStockToken`, and reports a `stock_tokens` count. The skill doc's
  hardcoded "~228 tokens" claim, stale against the 658-entry list, is gone
  (#745).
- Email channel outbound sends no longer fail for every agent-initiated
  message. `EmailChannel._resolve_target` read only `metadata["to"]` and the
  in-memory inbound-thread table, so the built-in `message` tool (which writes
  the target as `metadata["recipient"]`) and scheduler / heartbeat delivery
  (which pass the bare address as `reply_to`) both raised
  `ValueError: email.send has no recipient for reply_to`. Recipients now
  resolve in order: `metadata["to"]`, `metadata["recipient"]`, the thread
  cache, then `reply_to` when it parses as an address; a fresh outbound mail
  with no thread also gets a real subject instead of `Re: (no subject)` (#598).
- **Security (SSRF, DNS rebinding):** the SSRF guard validated a URL by
  resolving its hostname once, but httpx resolved that hostname *again* when it
  opened the connection — so a short-TTL (rebinding) domain could answer with a
  public address for the guard and with `169.254.169.254` for the socket,
  handing an agent the cloud metadata endpoint and the instance credentials it
  serves. `agentos.tools.ssrf_client` adds a validating httpcore network backend
  that resolves and checks the destination itself at connect time and then
  connects to a validated IP literal, so the address that was checked is the
  address that is used; TLS is unchanged (SNI and certificate verification still
  run against the origin hostname). `web_fetch`, the media image fetch,
  `http_request` and `x_search` (metadata-endpoint floor only, so localhost and
  LAN targets keep working) and skill-dependency downloads all fetch through it
  (#516).
- Gemini context-overflow errors classify as `CONTEXT_OVERFLOW` again. Gemini
  reports overflow as `the input token count (X) exceeds the maximum number of
  tokens allowed (Y)`, which no marker matched, so it fell through to the
  `status_code == 400` branch and surfaced as `BAD_REQUEST` — the turn died
  instead of taking the `COMPACT_AND_RETRY` path (#657).
- Anthropic context-overflow errors do the same. `prompt_too_long`,
  `exceed context limit`, `request_too_large` and `request size exceeds` join
  the marker list, so an overflowed Anthropic turn compacts and retries rather
  than surfacing a bad-request error to the user (#613).
- The `@sandboxed` decorator derives a valid argv for `git_diff`. The
  `argv_factory` produced a command line the sandbox could not run, so the
  tool failed under sandboxing rather than being inspected and allowed (#614).
- `web_fetch` decodes the body with the charset the server advertised
  (`Content-Type`'s `charset` parameter) instead of a hard-coded UTF-8 decode,
  so ISO-8859-1, Shift_JIS and GBK pages no longer reach the model as runs of
  U+FFFD. The encoding is snapshotted inside the client block before any body
  read, matching what `http_request` already does.
- `MemorySyncManager` passes the filesystem mtime its watcher already captured
  to `LongTermMemoryStore.index_file()`, for both watched memory files and
  knowledge-base documents. Persisted freshness and retrieval recency now
  track the source file rather than the moment the sync ran, matching the
  direct ingestion path — and without an extra stat (#649).
- The scheduler cancels its startup catch-up tasks on shutdown. They were
  fired and never retained, so a shutdown mid-catch-up left them running
  against a closing runtime instead of being cancelled and awaited with the
  regular timer tasks (#655).

### Security

- `GET /api/approvals` is no longer exempt from per-IP rate limiting. The
  endpoint serializes every pending exec/plugin approval — command, argv and
  params — and takes a SQLite read on each call, so the carve-out let any
  caller that clears the auth gate poll it at unlimited rate: continuous
  observation of pending tool-call arguments, and enough SQLite read pressure
  to stall the approval/chat pipeline. On the default `auth.mode="none"`
  (loopback-confined) that is any local process; under token auth it is any
  token holder. `HEAD` is covered too — Starlette serves it from the same
  route, so it runs the same handler.

  It is now counted in a dedicated per-IP bucket rather than the shared
  `/api/*` one, because the Web UI polls it every 1.5s (~40 req/min per open
  tab) and the shared default of 100/min would have 429'd operators out of
  their own approval queue. The cap is `AGENTOS_RATE_APPROVALS_MAX_REQUESTS`,
  default 300 per window. Being per-IP, it bounds a single source; it is not a
  defence against a distributed one (#569).
- Proxy names are no longer writable through any AgentOS surface. `set_env_var`
  (and the Web UI, `agentos env set`, and the gateway RPC) could previously
  write `AGENTOS_LLM_PROXY`, which `gateway/llm_runtime.py`, `provider/openai.py`
  and `provider/auxiliary.py` apply to every provider client — letting an agent,
  or a prompt injection reaching one, route all model traffic through a proxy of
  its choosing and read the `Authorization` header off it. `AGENTOS_LLM_PROXY`,
  `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and `NO_PROXY` now join
  `env_policy.WRITE_DENYLIST`, matched in **any casing** — the proxy readers
  (`urllib.request.getproxies_environment()`, which httpx goes through)
  lower-case every name they find, so denying only the two conventional
  spellings would leave `Http_Proxy` as an equivalent way in. `AGENTOS_TRUST_ENV`,
  which decides whether the ambient `*_PROXY` names are honoured at all, is
  denied with the other posture names. Values exported in the shell or
  hand-written into `~/.agentos/.env` keep working; only writing through
  AgentOS is refused (#550).
- **Trusted-proxy auth validates the transport peer, not a header substring.**
  `auth.mode = "trusted-proxy"` admitted any request whose client-supplied
  `X-Forwarded-For` merely *contained* the configured proxy string — the real
  peer was never checked, so any network peer could send
  `X-Forwarded-For: <proxy>` and get full Control RPC access. The gate now
  requires `request.client.host` to be in the trusted-proxy set; once that
  passes, `XFF` is honoured downstream for client identity, which is what the
  mode exists for (nginx / Caddy / ALB all set it). The trust check is a single
  shared `peer_is_trusted_proxy` helper used by `AuthMiddleware`,
  `RateLimitMiddleware` and the RPC `resolve_auth` layer — which previously had
  no trusted-proxy branch at all — so the two gates cannot drift (#568).
- **Cron webhooks cannot reach cloud metadata endpoints.**
  `validate_webhook_url` checked only scheme and hostname, so a cron job could
  POST its run output — model output and tool results — to AWS IMDS, the GCP or
  Azure metadata service, or anything else in the link-local range, and the
  response would come back as the delivery result. The shared metadata floor
  `http_request` already uses is now applied on create, on update, and at
  delivery time. Localhost hooks keep working (#574).
- **`web_fetch` downloads are capped at a hard byte limit.** The whole response
  body was buffered into memory before `max_chars` was applied — `max_chars`
  truncates what the model sees, not what is downloaded — so one chunked
  response with no (or a lying) `content-length` could exhaust process memory
  and take the agent or gateway down; the 30s timeout bounds time, not bytes.
  The response is now streamed and reading stops at
  `AGENTOS_WEB_FETCH_DOWNLOAD_LIMIT` (default 1 MiB), with `truncated=True`
  when the cap is hit. The response is closed only after the redirect
  `Location` header is read, so a 3xx with no `Location` no longer fails
  against a closed stream (#502).
- **The exec approval cache parses every `rm` in a compound command.** It used
  `re.search`, which stops at the first match, so `rm A; rm -rf /` had its
  second invocation skipped entirely — the destructive target never reached the
  intent scan. Every `rm` is now tokenized independently with `re.finditer`,
  with capture stopping at shell separators. Regression tests pin both layers:
  every separator ends an `rm` invocation, and a sensitive *read* in a later
  segment is still refused at the tool boundary by `exec_command`'s
  whole-command scan (#512, #676).

## [2026.9.1] - 2026-09-01

### Added

- Observability for long-running gateways: a Prometheus `GET /metrics` endpoint
  backed by thread-safe multi-dimensional `Counter` / `Gauge` / `Histogram`
  types wired to `TaskRuntime`, an `OtlpTraceSink` that exports `TraceEvent`
  records to any OpenTelemetry collector over HTTP/JSON (`/v1/traces`), and a
  log-retention sweeper that prunes `~/.agentos/logs/**` by TTL age and by a
  maximum total disk budget so a gateway left running for months no longer
  fills the disk (#367).

### Changed

- Project knowledge is now capped at 24,000 characters on write — the same
  ceiling the per-turn injection applies — instead of 32,000. Text between the
  two caps used to save fine, echo back intact from the API, and then be
  silently truncated out of every turn with only the model able to see the
  marker. Rows already above the new cap keep working (validated on the next
  write, truncated at injection until then), and the Web UI knowledge editor
  now shows a character counter for the real limit.

### Security

- The `projects_*` agent tools are now scoped to the calling session.
  `projects_list` used to hand the model every project's knowledge text and
  `projects_update` accepted any `project_id`, so one prompt-injected
  instruction in any member session could read all knowledge and overwrite
  another project's — text that then runs inside the system prompt of every
  member session of that project, every turn. `projects_move_session` likewise
  accepted arbitrary session keys, allowing the same hand-off by moving a
  victim session into a poisoned project. Now `projects_update` edits only the
  calling session's own project, `projects_list` includes knowledge only for
  that project, and `projects_move_session` moves only the calling session;
  cross-project management stays on the Web UI / CLI / RPC surface, which is
  control-plane only.
- Gateway token authentication now compares secrets in constant time. The four
  token gates (`resolve_auth` for WebSocket/RPC, the HTTP `AuthMiddleware`, the
  upload route and the audio-transcription route) used `==`/`!=`, which
  short-circuits on the first differing byte and leaks the token byte by byte
  under timing analysis. All four route through a shared `token_matches` helper
  built on `hmac.compare_digest` that fails closed on a missing or empty
  configured token; the auth contract is otherwise unchanged (#498).
- The sensitive-payload egress guard now inspects URL userinfo. It scanned path
  segments and query values only, but httpx turns `https://user:sk-…@host/` into
  an `Authorization: Basic` header on the wire, so a vendor-shaped credential
  parked in userinfo egressed unchecked through `http_request`, `web_fetch`
  (on every redirect hop) and the media `image` tool. Username and password are
  now percent-decoded and matched, raising a `sensitive_url_userinfo` marker
  (#499).
- `http_request` now caps what it downloads, not just what it returns. The
  request was issued non-streaming, so httpx buffered the whole body into
  memory before the 1 MB model-facing limit was applied — a chunked response
  with no (or a lying) `content-length` read fully into RAM, letting one
  attacker-influenced URL exhaust process memory. The response is now streamed
  and accumulation stops at a hard byte ceiling, reporting `download_capped`
  (#508).
- Scheduler `timeout_seconds` is bounded on both cron create and update.
  It was accepted unvalidated: `<= 0` makes `asyncio.wait_for` run the handler
  with no wait at all, and a huge value holds a model turn open for years — a
  scheduler denial of service from a single `add`/`update` call. Values below
  1 second or above 24 hours are now rejected (#570).

### Fixed

- `robinhood-rwa-addresses` no longer answers a company question with a
  community token that impersonates it. Robinhood Chain is permissionless and
  the public token list carries both kinds: two entries are named "GameStop"
  with symbol `GME`, and the lookup stripped the `• Robinhood Token` suffix —
  the only thing telling them apart — before ranking, so which address came
  back was down to list order. Asking for `NET` returned the "NetNet" community
  token above Cloudflare. The lookup now matches Stock Tokens only (opt back in
  with `--include-community`, where real listings still rank first), tags every
  match with `isStockToken`, and reports a `stock_tokens` count. The skill doc's
  hardcoded "~228 tokens" claim, stale against the 658-entry list, is gone.

- Two clients editing the same project no longer overwrite each other.
  `projects.update` used to read the whole row, apply the change, and write
  every column back, so a rename holding a stale row silently reverted a
  concurrent knowledge save. Updates now write only the fields passed, and the
  Web UI sends the `updatedAt` it last read so a lost race returns a
  `project.conflict` error (draft kept, latest version loaded) instead of
  clobbering. Same-millisecond writes get distinct `updated_at` values, and a
  unique index on project names (V012) backstops the duplicate-name check
  under concurrent creates.
- The Projects page now listens to the gateway's `projects.changed` /
  `sessions.changed` broadcasts, so another client's create, rename, delete,
  or session move shows up without pressing Refresh. Moving a session between
  projects via `sessions.patch` also broadcasts `projects.changed`, keeping
  other clients' session counts fresh, and the move can no longer be reverted
  by a simultaneous field patch on storage-only session managers.
- The Projects page no longer renders its loading and error states as the
  "No projects yet" empty state (with a create button) — loads show a spinner
  and failures show the error with a Retry action. Browser back/forward can no
  longer leak one project's unsaved draft into another project's editor, and
  a saved knowledge edit no longer flashes the stale pre-save text.

- Router metadata no longer reports a model the provider never ran. An explicit
  model — a durable `config.agents[].model`, a session pin, or a per-call
  override — beats the Pilot Router's pick when `PromptAssemblerStage` resolves
  the final model, but the metadata kept advertising the route as applied, so
  the Web UI router HUD, the `DoneEvent`, per-turn usage and the savings figures
  all named the routed model and credited savings for a route the turn never
  took. The decision is now demoted the same way the `observe` rollout phase
  already does it (`routing_applied=false`, tier and model kept on the record as
  advice), and per-turn savings are priced from the model that actually ran —
  which also corrects the cost basis reported during `observe` (#586).
- Two provider failures that made whole model families unusable. Requests to
  the `opencap` and `bankr` provider kinds now carry the required `x-api-key`
  header on chat completions and model listing, instead of failing with
  `HTTP 401: API key required for remote API access`. And Gemini reasoning
  models no longer reject tool calls with `HTTP 400: Function call is missing a
  thought_signature`: the signature is captured from streamed and non-streamed
  deltas, carried on `ToolUseEndEvent` / `ContentBlockToolUse` / `ToolCall`
  through the turn loop, session sanitization and history deserialization, and
  echoed back when messages are rebuilt (#519).
- `agentos upgrade` no longer leaves orphaned processes on Windows. On a
  timeout, `_kill_process_group()` called `proc.kill()`, which terminates only
  the direct child — grandchildren (compilers, downloads, nested Python runs)
  survived and kept file locks on the virtualenv. Windows now uses
  `taskkill /T /F /PID` to kill the whole tree, falling back to `proc.kill()`
  only if that fails; POSIX still uses `os.killpg` SIGTERM→SIGKILL (#536).

## [2026.8.29] - 2026-08-29

### Added

- Memory Web UI view and knowledge-base document ingestion. The console gets a
  browsable `/memory` view (sidebar entry, `g m` chord) with a curated-memory
  editor, a knowledge-base document table, a raw source-file explorer and a
  semantic search explorer. Behind it, `memory.ingest` grows multi-format text
  extraction and directory ingestion (PDF, DOCX, PPTX, Markdown, text, CSV,
  JSON/YAML and code files) over `<workspace>/knowledge_base/`, exposed as
  `memory.curated.*` and `memory.knowledge_base.*` JSON-RPC methods and as
  `agentos memory ingest` / `agentos memory curated` on the CLI (#368).

- Email channel (`type = "email"`). A mailbox is now a first-class channel:
  inbound over IMAP polling, outbound over SMTP with `In-Reply-To`/`References`
  so replies stay in the originating thread. No platform app registration —
  just IMAP/SMTP credentials. One mail thread is one session, quoted history is
  stripped before the text reaches the model, HTML-only mail is flattened to
  text, and inbound attachments plus generated artifacts ride the shared
  attachment pipeline under the usual size limits. Access is a required
  fail-closed `allowed_senders` From-address allowlist (exact addresses or
  `*@domain` patterns); mail from the agent's own address and anything marked
  auto-generated (`Auto-Submitted`, `X-Autoreply`, `List-Id`,
  `Precedence: bulk`) is dropped so an autoresponder cannot start a mail loop
  (#369).

### Changed

- Channel session keys: a DM-shaped channel whose surface is itself threaded
  can opt into one session per thread with `metadata['dm_thread_scoped']`.
  Adapters that do not set it keep one session per peer, so Slack, Discord and
  Telegram DM keys are unchanged.

### Fixed

- Security: the git tools (`git_status`, `git_diff`, `git_log`, `git_commit`)
  now mask credentials in their output before it reaches the model. `git_diff`
  returns working-tree and staged file content verbatim, so a `.env` that was
  committed once kept reaching the model in cleartext on every diff, while the
  sibling file surfaces (`read_file`, `grep_search`) already redacted. Masking
  happens at the one `_run_git` chokepoint, on the sandboxed and subprocess
  paths and on success and failure alike. The assignment pass runs
  unconditionally (`code_file=False`) because a diff is arbitrary repository
  content and the git argv says nothing about what is coming back, and the
  non-reusable `«redacted:…»` sentinel is used because an agent may pipe a diff
  straight back through `git apply`.
- Security: a named credential on a diff line no longer escapes the assignment
  redaction pass. The token-start anchor did not admit the diff marker, so
  `+MY_SECRET=…` went unmasked where `MY_SECRET=…` was masked; vendor-prefixed
  keys were still caught by the shape pass, non-vendor named secrets were not.
  The anchor now accepts one or two marker columns, covering the combined diff
  a conflicted merge produces as well as the ordinary unified form.
- Slack sends and scheduler webhook deliveries now survive a transient network
  blip. Both routed their HTTP calls straight at `httpx` and failed on the
  first error; they now go through the same `retry_request` helper Discord
  already uses (exponential backoff with jitter on 429 — honouring
  `Retry-After` — 500/502/503/504, connect errors, and read timeouts). Fatal
  statuses such as 400/401 still fail on the first attempt, and the webhook
  retry keeps the stock 3-retry/1s-base budget so its worst case stays inside
  the cron job's own timeout. Note that retrying a read timeout on
  `chat.postMessage` or a webhook POST can duplicate a delivery the receiver
  already accepted — the same trade-off Discord has always made; the webhook
  payload's `jobId` is the receiver's dedupe key.

- Security: `execute_code` output is redacted before it reaches the model.
  `shell.py` already ran `redact_terminal_output` on every output surface, but
  `execute_code` bypassed redaction entirely, so a script printing `os.environ`
  or reading a credential file leaked every secret verbatim into the
  transcript. Redaction now happens at `_execution_result_json`, the single
  choke point for all eight return paths (#490).
- Security: the `image` tool no longer buffers an unbounded response body
  before checking its size limit. `_fetch_image_url` read `resp.content` in
  full and only then compared against the 20 MB ceiling, so an oversized or
  chunked body could exhaust process memory. The response is now streamed and
  the read stops the moment the accumulated size passes the limit; each
  redirect hop is still SSRF-checked before its body is read (#506).
- Security: the GitHub skill-hub source caps blob downloads. `GitHubSource.fetch()`
  buffered every blob of a skill directory with a non-streaming `client.get`,
  with no per-blob cap and no total budget, so a hostile repo could push the
  installer into RAM exhaustion. Blobs are now streamed against a per-blob
  ceiling (8 MiB) and a cumulative budget (32 MiB), the response is closed in a
  `finally`, and a blob over the cap fails closed rather than installing a
  truncated bundle (#510).
- Scheduler: one-shot `AT` schedules in the past are rejected by
  `SchedulerOps.add()` and `update()` (5s skew tolerance) instead of being
  stored with a stale `next_run_at` that fires on the very next tick (#486).
- Scheduler: `next_due_at` now reports the actual runnable time,
  `MIN(MAX(next_run_at, backoff_until))`. It previously looked only at
  `next_run_at` while `iter_due` also waits on `backoff_until`, so after a few
  failures on a frequent cron the timer woke early, yielded nothing and
  busy-spun SQLite for the whole backoff window (#537).
- MCP stdio: the live reader uses `readexactly` instead of `read(n)`, which
  could return a short buffer and truncate a chunked tool result into a
  `json.loads` failure; EOF now raises a clear truncated-body error (#537).
- Telegram: entity offsets are sliced on the UTF-16 grid. Offsets and lengths
  are UTF-16 code units but were applied to a Python `str` by code point, so an
  emoji before `/help@mybot` in a group made the bot ignore a command aimed at
  it (#537).
- Provider failover: an exhausted fallback chain raises the explicit
  `IndexError("No more provider fallbacks available")`.
  `next_fallback_after_failure()` advanced the chain index unbounded and
  surfaced a bare out-of-range `IndexError` from `_build_provider` (#488).
- Discord: `_dispatch_loop` keeps dispatching after a reconnect. Opcode 7/9 and
  a dropped socket reconnected and then returned from the loop — heartbeat
  resumed and health still read connected, but messages and slash commands were
  never read again (#538).
- Setup: cancelling xAI sign-in stops the poll loop. Cancel only reset the
  visible card, so an expiry could paint an error after dismissal and a
  restarted sign-in could be wiped by the old loop completing; cancel and start
  now bump a generation counter (#538).
- Workspace paths: a real nested `workspace/` folder inside the configured root
  is no longer stripped. Any absolute path containing a `workspace` segment was
  rewritten from the last such segment, so reads and writes landed on a sibling
  file; paths already inside the root are left alone and sandbox
  `/workspace/...` still remaps (#538).
- Web UI: the projects page header stacks on mobile instead of overflowing.

## [2026.8.28] - 2026-08-28

### Added

- Projects. Chat sessions can now be grouped into projects — cross-agent, so
  sessions of any agent can join the same project (a project's agent field is
  only the default for "new chat in project") — each carrying a free-form
  **knowledge** text that is injected into the system prompt of every member
  session (as an untrusted-wrapped `Project Knowledge`
  block, re-read each turn so edits land on the next turn). Surfaces: a new
  Projects page in the Web UI (create/rename/edit knowledge/delete, "New chat
  in project", session list per project), project badge + filter + "Move to
  project" on the Sessions page, project tiers in the chat session switcher,
  an `agentos projects` CLI group (`list`/`create`/`show`/`update`/`delete`/
  `move`), `projects.*` JSON-RPC methods plus `projectId` on
  `sessions.create`/`sessions.patch`/`sessions.list`, and agent-facing
  `projects_*` tools with `session_search scope=project` for searching sibling
  transcripts. Existing databases migrate automatically (V011); old sessions
  come up project-less, and deleting a project detaches its sessions instead
  of deleting them.

### Fixed

- Cron: day-of-week `7` is Sunday again, so `0 0 * * 7` schedules Sundays
  instead of being rejected (#478).
- Cron: a reversed range in a stepped field (`30-20/5`) is refused up front
  with a clear error instead of parsing into surprise fire times (#480).
- Cron: month and day-of-week names are case-insensitive — `jan`, `JAN` and
  `Jan` are the same month, `sun`/`SUN` the same day (#482).
- Scheduler: the timezone alias on a legacy expression schedule is honored
  instead of silently falling back (#485).

## [2026.8.27] - 2026-08-27

### Added

- Spend budgets. A new `[budgets]` config section sets money ceilings per
  session, per UTC day, per agent, and per channel. A turn that starts at or
  above a hard limit is refused before any provider call with a
  `budget_exceeded` error naming the scope and the number; a matching
  `*_warn` threshold raises a one-shot `budget_warning` without stopping the
  turn. Ceilings are re-checked between iterations within a turn as well, so a
  single turn with a long tool loop cannot run past one. Spend is persisted to
  `~/.agentos/state/spend_ledger.db`, so a ceiling survives a gateway restart —
  a runaway overnight loop cannot be reset by a crash-and-respawn. Nothing is
  enforced until an operator sets a number.

- `aero-stock-lp` joins the Bankr skill hub. The skill range-LPs Coinbase
  tokenized equities (NVDA, AAPL, GOOGL, META) and AERO/USDC on Aerodrome
  Slipstream (Base) — opening, recentering, and exiting concentrated-liquidity
  positions, reporting pool status, NAV, yields, and P&L, and routing each
  position to whichever side pays more at this epoch, staked for AERO emissions
  or unstaked for trading fees. It is published as a directory in
  `BankrBot/skills`, so it browses and installs through the existing repo half
  of the Bankr source with no new code path.

### Removed

- Three subsystems that shipped in the wheel while being dead or
  permanently-failing are gone (#362). The `onboard_agent` wizard — the
  `wizard.start` / `wizard.next` / `wizard.cancel` / `wizard.status` RPC
  methods plus their state machine — had no caller in the frontend or the CLI
  and no side effect: its terminal step returned the collected answers and
  never created an agent, while its hardcoded model list had gone two
  generations stale. The Agents view already creates agents through
  `agents.create`. The `canvas` and `nodes` built-in tools validated their
  `action` argument and then raised `ToolError` unconditionally; no node
  runtime exists anywhere in the tree to configure, and only
  `exposed_by_default=False` kept them from failing in front of a model.
  `tools/visibility.py` no longer exports `filter_by_profile` (returned its
  input) or `profile_allows_tool` (returned `True`), nor does the dispatch
  chain run the `ProfilePolicy` that only called them — profile enforcement
  now has one home in `tools/policy_config.py`. `ToolProfile` and
  `resolve_profile` stay; they are the live seam.

- The `agentos dist` install inventory no longer advertises built-in tools that
  are not in the wheel. `bundled_tools` listed `nodes` (deleted above) and
  `agent` (no such module for some time), so an inventory diff across releases
  showed capability that was not there. A new parity test asserts every name in
  `BUNDLED_TOOLS` resolves to a module under `agentos.tools.builtin`.

### Changed

- `UsageTracker.check_warning()` is removed. It had no callers; the
  `[budgets]` session ceilings replace it with a configurable, enforced
  equivalent.

- The Bankr user-skill allowlist — the half that carries skills published from
  a wallet on bankr.bot — is now empty. `stock-premium-lp-manager` was retired
  from it in favour of `aero-stock-lp`, which covers the same tokenized-equity
  LP workflow from the repository. Copies already installed keep working; the
  slug is no longer offered for browse or install.

### Fixed

- `agentos chat`, `agentos sessions`, `agentos skills`, and `agentos env` now
  send the resolved gateway token when they open their own WebSocket
  connection, and honour `AGENTOS_GATEWAY_URL` consistently. `resolve_auth`
  grants no loopback exemption in token mode, so setting `auth.mode = "token"`
  previously broke all four commands even on a purely local install — the
  token resolver existed (`default_gateway_token`) but these call sites never
  used it. `chat` additionally ignored `AGENTOS_GATEWAY_URL` entirely and
  always dialled the hardcoded `ws://localhost:18791/ws`.

- Bankr catalog cards all wear the Bankr brand mark again. `aero-stock-lp` is
  the one entry in `BankrBot/skills` whose `catalog.json` ships a `logo`, so it
  rendered that artwork while every other card in the partner tab showed the
  Bankr symbol. The Bankr source now ignores the payload's logo entirely —
  membership in the catalog is the brand, and a repository-side edit can no
  longer repaint a partner card's identity.

- The Control UI bootstrap endpoint no longer leaks host details to any website
  the operator visits. `{control_ui.base_path}/api/bootstrap` sat inside the
  prefix that is exempt from the loopback Origin guard, so with the default
  `cors.allowed_origins = ["*"]` any page could `fetch()` it cross-origin and
  read the absolute config file path (which reveals the OS username) along with
  the configured `auth_mode`. The bootstrap payload no longer carries
  `config_path` at all — the console reads it from the authenticated
  `doctor.status` RPC instead — and the Origin guard's Control UI exemption now
  stops at `{base_path}/api/`, so the shell and its fingerprinted assets stay
  exempt while every JSON route under the prefix is fenced on the loopback
  binds the guard covers. `AuthMiddleware` gets the same narrowing, with a
  single carve-out for `/api/bootstrap` itself, which the console must read
  before it holds a token. Fixes #351.

- `auth.mode = "password"` no longer admits the gateway unauthenticated. The
  mode was advertised and env-bound (`AGENTOS_AUTH_PASSWORD`) but had no branch
  in `AuthMiddleware.dispatch`, so it fell through to the unauthenticated pass
  and left the whole non-RPC surface — `/api/system/status`, `/api/config`,
  `/api/v1/files/upload`, `/api/audio/transcribe` — open on a loopback bind. Any
  typo'd mode did the same. `auth.mode` now validates against the modes the
  gateway actually implements (`none`, `token`, `trusted-proxy`) and refuses
  anything else at load time with a message naming the fix, and the middleware
  fails closed with `401` on any mode without an enforcement branch — the config
  object is read live, so a runtime mutation cannot reopen the hole. `auth.mode`
  is also case- and whitespace-normalized now (`" TOKEN "` loads as `token`), and
  `agentos.toml.example` plus the setup guide no longer list `password` as a
  choice. Closes #352.

- Credential masking no longer rewrites ordinary source code. The
  `Authorization` / `x-api-key` header names matched as substrings
  (`"requiresApiKey": False`), their value ran past the closing bracket
  (`{"xi-api-key": api_key}` lost its `}`), a bare number was masked as a
  credential, a vendor prefix matched mid-base64 (`AKIA…` inside an embedded
  font blob), and a PEM block spanning two adjacent string literals swallowed
  the code between them. Header names now match on a segment boundary, values
  stop at the punctuation that closes them and skip numbers and `<placeholder>`
  forms, prefixes need a left boundary, and a PEM span must have a base64 body.
  A PEM block in a `read_file` window is masked line by line, so the line
  numbers the reader computes its next `offset=` from stay correct.

- The `NAME=value` pass now recognises quoted keys (`"client_secret": "…"`), so
  credentials in JSON and YAML config are masked as the docstring always said
  they were.

### Security

- Installing a skill from ClawHub no longer unpacks the downloaded zip
  unbounded. `ClawHubSource.fetch` read every entry into memory with no cap on
  entry count or uncompressed size, so a few tens of KB of nested deflate — a
  classic zip bomb — could exhaust the gateway's memory and take the process
  down. The download is now streamed against a size ceiling — httpx gunzips a
  `Content-Encoding` body with no limit of its own, so a buffered read could
  have been filled before any zip cap got a say — and the archive is refused
  past an entry count, a per-entry size, and a total uncompressed size. Each
  entry is decompressed in chunks against a running total, so an archive that
  understates `ZipInfo.file_size` is caught mid-read rather than trusted. A
  hostile archive also fails closed rather than raising through the installer:
  an entry flagged encrypted, an unsupported compression method, or a truncated
  deflate stream reaches the caller as "no bundle", not as an exception that
  aborts a whole lockfile sync. Entry paths are also checked against
  Windows-style escapes (`..\`, `C:\`), which
  `posixpath.normpath` leaves intact; previously only the installer's resolve
  check caught those. Closes #357.

- `read_file`, `read_spreadsheet` and `grep_search` now mask credentials in the
  content they hand back to the model, and so do the two channels that quote
  file content alongside them: `edit_file`'s closest-match hint, and terminal
  output from a command that reads a credential file (`cat ~/.aws/credentials`).
  Previously the sensitive-path denylist was the only thing protecting a secrets
  file, and that denylist is lifted entirely under elevated-full mode — which
  cron `agent_turn` jobs run by default — so `read_file ~/.aws/credentials`
  returned the raw keys into the persisted transcript. Masking uses a
  non-reusable `«redacted:…»` sentinel, DSN and URL passwords included, so a
  value read out of a config file cannot be written back over the working one.

  How much of the pass runs depends on the file. Shape-matched credentials
  (`sk-…`, JWTs, PEM blocks) are masked everywhere; the name-driven pass, the
  only one that catches a shapeless secret like `aws_secret_access_key`, runs
  everywhere except source code, where it would mask identifiers and hand back
  code that no longer matches the file. Closes #355.

## [2026.8.24] - 2026-08-24

### Added

- Channel tool approvals are now native interactive surfaces. Telegram inline
  keyboards, Slack Block Kit actions, and Discord message components render an
  Approve/Deny pair for a gated tool call instead of asking the operator to type
  a reply. Every click is authorized before it is honoured: the clicker must
  pass the channel's own access policy and be an admitted paired user, the
  approval is bound to the `sessionKey` that raised it so a click from another
  session is refused, and the surface is offered only in DMs, where the session
  key is `PER_CHANNEL_PEER` and the approver is unambiguous. Slack request
  signatures are verified against the raw request body rather than a parsed
  form, so verification no longer depends on the ASGI body having survived a
  read. Closes #364.

- Cost visibility. A usage ledger records the cost of each turn and attributes
  it per tool and per skill through a `ContextVar` that follows the call into
  nested execution, and a new `agentos cost` command queries it with filters for
  session, model, tool, skill, and time range, plus export. The router gains a
  `cost_aware` flag (on by default) that substitutes the cheapest tier capable
  of the request; image-only tiers are filtered out before the comparison, so a
  text request is never routed to an image model. Closes #366.

- Aeon (`aeonfun/aeon`) joins Robinhood, Bankr, and Capminal as a Partner Skills
  source in the Skills hub, with the partner tabs ordered Robinhood, Bankr,
  Aeon, Capminal, Community.

### Fixed

- The gateway no longer accepts an auth token from the query string, where it
  would be captured by proxy and server access logs; the uvicorn access log is
  gated behind `config.debug` for the same reason. Closes #350.

- Rate limiting reads `X-Forwarded-For` only from a verified trusted proxy, and
  the per-client dict is bounded, so a spoofed header can neither bypass the
  limiter nor grow it without limit. Closes #354.

- Unhandled gateway exceptions are redacted before they reach the client; the
  detail is shown only when `debug` is set. Closes #353.

- The `browser` tool refuses `data:` URLs, which could otherwise carry a page
  past the SSRF check and the domain allowlist; `about:blank` remains the only
  permitted hostless target. Closes #356.

- The `usage cost` fallback path declines query filters it cannot honour instead
  of silently dropping them and returning an empty result set.

### Removed

- Dead configuration keys that no code read: `sandbox.network_default` (#360),
  the memory daily-note keys (#405), and `subagents.archive_after_minutes`
  (#407).

### Docs

- `cron_default_mode` — the default elevation posture for unattended cron jobs,
  shipped in 2026.8.21 — is now documented where it is set and where it is read:
  `agentos.toml.example`, the bundled `agentos` skill, and the approvals and
  permissions guide. (#413)

## [2026.8.23] - 2026-08-23

### Added

- A `browser` built-in drives a real browser from the agent, backed by the
  agent-browser CLI (Vercel Labs, Apache-2.0): navigate, read a page as an
  accessibility snapshot with element refs, click, type, fill, wait, run
  JavaScript, answer native dialogs, and screenshot. It runs managed and
  headless by default; attach mode drives the operator's own browser when they
  opt in. Policy is enforced in AgentOS rather than delegated to the engine —
  SSRF checks on navigate and on the post-redirect URL plus a private-page guard
  on reads, `file:` refused while `data:`/`about:` pass, `eval` SSRF-pre-scanned
  in both modes with an opt-in `restrict_evaluate` denylist and a post-eval URL
  recheck, `type`/`fill` refusing credential-shaped text, and every payload the
  engine returns crossing into the transcript inside the untrusted envelope and
  through credential redaction. The engine subprocess starts from a minimal
  environment, never `os.environ`, so the gateway token and provider keys are
  unreachable from it. An optional `allowed_domains` bounds navigation, and the
  tool sits in `group:web`, so denying web denies it.

- Provider failover is now health-aware. A circuit breaker counts consecutive
  provider-health failures (overload / gateway 5xx, transport errors, rate
  limits) per configured provider id; after
  `llm.circuit_breaker.failure_threshold` failures (default 3) the provider is
  skipped for a cooldown window (default 60s, doubling per consecutive trip up to
  `max_cooldown_seconds`), and one half-open probe per window re-closes it when
  the provider recovers. Failover used to be purely reactive and per-request —
  every turn during an outage paid the full timeout on the dead primary before
  falling back, because `ModelSelector` reset to the primary each turn. Breaker
  state is shared across per-turn selector clones, so detection is paid once
  per outage instead of once per turn. Request-shaped failures (unknown model,
  bad request, context overflow, auth, billing) never trip the breaker, and if
  every link in the chain is in cooldown the primary is still used. State is
  surfaced in `agentos providers status` (new `circuit` column),
  `agentos doctor` (`provider.circuit.open` / `provider.circuit.half_open`), and
  `GET /api/system/status` (`circuitBreaker` / `circuitBreakers`). (#365)

### Changed

- Chart artifacts in the Web UI download as a rendered screenshot image instead
  of a raw JSON link, so the button hands over the chart people actually see.

### Fixed

- A pinned turn no longer shows another turn's router-fx strip. The
  `route_pinned` early-return swept only live strips from the dock, so a settled
  strip from an earlier turn lingered above the composer and read as this turn's
  selection even though the composer pill showed the pinned model. Every
  router-fx strip for the current session is now swept on the pinned path —
  live and settled alike — while strips from other sessions are left untouched.
  (#345)

- Skill dependency installs work for every kind a skill can declare. Three
  code paths carried their own idea of what `install.kind` meant — the Skills
  page executor knew `brew`/`uv`/`download`, the `install_skill_deps` tool knew
  `brew`/`node`/`go`/`uv`, and the install hints rendered a third, different set — so the
  seven bundled gmgn skills, which declare `kind: npm`, were uninstallable
  through both executors ("Unsupported install kind: npm"), and `apt` failed
  the same way. All three now read one canonical vocabulary and one command
  builder in `agentos/skills/install_kinds.py`: `brew`, `npm`, `go`, `uv`,
  `download`, and `apt`, with `node` kept working as an alias for `npm`. The
  command shown as an install hint is now literally the command that runs.
  `apt` (needs root) and `download` (needs a fetch plus a chmod) stay
  hint-only, and say so instead of reading as unsupported. A `uv` spec that
  declares `bins` installs with `uv tool install`; one that doesn't — a library
  like `openpyxl` — keeps using `uv pip install`, which the agent tool used to
  get wrong. Pinned versions (`gmgn-cli@1.2.3`, `openpyxl>=3.1`) now survive the
  value allowlists instead of losing their install hint, an `apt` package can no
  longer end in the `-` that turns an install line into a removal, and the
  `download` hint validates and quotes its URL rather than interpolating it
  raw. (#358)

## [2026.8.21] - 2026-08-21

### Added

- Inbound Telegram voice messages, audio files, and round video notes are
  transcribed before the turn is built, and the speech-to-text output becomes
  the message text. A voice note used to reach the agent as the placeholder
  `[voice]` with the audio stripped, so the only way to be understood on a
  phone was to type. The ElevenLabs STT call was factored out of
  `audio_transcription.py` into a shared helper and wired into channel message
  ingestion, so `voice`, `audio`, and `video_note` payloads all take the same
  path. A default 120-second duration limit (configurable through
  `max_voice_duration_s`) and a 30 MB size limit are checked before the
  download; over either limit, or on an STT failure, the sender gets a reply
  saying so and the message still reaches the agent under its placeholder
  rather than being dropped. The channel download limit is relaxed to 30 MB for
  `audio/` and `video/` types while the attachment whitelist stays strict —
  raw audio is stripped once transcribed. Group mention detection now also
  admits replies that target the bot, by user id or by username. (#312, #317)
- `agentos skills init <name>` scaffolds a local custom skill that passes the
  publish gate on the first try: a `SKILL.md` with clean YAML frontmatter and a
  body long enough to clear the 20-character validation, plus
  `scripts/run.py` and its entrypoint mapping under `--with-script`. Names are
  validated against `^[a-zA-Z0-9][a-zA-Z0-9.-]{0,63}$` so a name cannot walk out
  of the target directory, and an existing file is only overwritten with
  `--force`; other files in the directory are left alone. The target resolves
  through the usual layer order — `~/.agentos/skills`, `~/.agents/skills`,
  `<workspace>/.agents/skills`, `<workspace>/skills`. (#316, #321)

### Changed

- Scheduled agent turns (`agent_run` cron jobs) are elevated by default,
  running in `bypass` mode instead of needing a per-job opt-in — an unattended
  turn that stops to ask for an approval nobody is there to give is a turn that
  does nothing. The new global `cron_default_mode` field on `PermissionsConfig`
  holds the default, and the router resolves effective elevation at execution
  time from the `handler_key` now carried in the cron envelope. Every other
  unattended kind — reminders, system events, script runs — stays strictly
  unelevated, and an explicit `--no-elevated` on any of them is honoured rather
  than rejected. Elevated warnings log `source="config"` or `source="job"` so
  the log says how elevation was granted, and the effective value is shown on
  Web UI job cards and in the CLI `cron list` table. The wire-level `elevated`
  field keeps meaning "explicit override", so existing jobs read back
  unchanged. (#311, #323)
- Web content the agent reads is wrapped in the same `<untrusted source='…'>`
  envelope the system prompt teaches, through a new `wrap_untrusted_boundary`
  helper in `safety/injection_guard.py`. `web_fetch` had its own
  `<external-content>` tag, which the dispatch layer did not recognize: a
  tool-call marker planted in a fetched page got zero enforcement. It now
  trips the refusal path like any other untrusted fragment. Only nested
  `<untrusted>` markers are entity-escaped, so the page itself passes through
  verbatim and stays readable; the escaping is idempotent, so truncation
  re-wrapping still works. `http_request` wraps its text `body` and
  `body_preview` with the fetched URL as the source, with the 10k text cap
  applying to the payload rather than the envelope. Binary and base64 paths are
  unchanged, and `web_search`/`x_search` snippets stay out of scope. (#339,
  #340)
- The core system prompt drops `## AgentOS CLI Quick Reference` — two
  hardcoded commands that drift from the real CLI, whose canonical references
  are the bundled `agentos` skill and `docs/cli.md` — and folds `## Workspace`
  into `## Runtime`, keeping each line's gating so OS and shell stay full-mode
  only and the working-directory line keeps its own condition. Reply Guidelines
  now open with "Lead with the answer or outcome; keep supporting detail after
  it". Net −124 characters, about 31 tokens, on a full-mode render. (#343,
  #344)

### Fixed

- Section headings in the rendered system prompt are no longer glued to the
  section above them. Any section whose last line was conditional closed with
  `{% endif -%}`, and the right-trim dash swallowed the blank line before the
  next heading — every full-mode prompt shipped so far rendered `# Agent` stuck
  onto `## Product Identity`, `## Image Generation` onto `## Memory Recall`,
  and `## Memory Recall` onto `## Memory Write Guidance`. (#343, #344)

## [2026.8.19] - 2026-08-19

### Added

- A cron job's `script` path may contain `{job_id}`, which the scheduler
  replaces with the created job's own id before the job is persisted, and the
  `cron` tool's add result now reports the resolved path as `script_path`. A
  job that keeps its files in a directory named after itself could not name that
  directory at creation time, because the id is minted by the create: the only
  route there was to stage the script elsewhere, add the job against the staging
  path, move the file, and repoint the job — four steps during which a live job
  points at a path it will not keep, and any run abandoned midway leaves files
  behind that nothing can attribute to a job. One `add` now does it. Works for
  a `script` job and for an `agent_turn` job's pre-run script, from the tool,
  the CLI, and the RPC surface alike, because the substitution happens in
  `SchedulerOps`. A stored path that somehow still holds the placeholder refuses
  to run rather than creating a directory called `{job_id}`. (#332)
- Skills can pin a section so `skill_view` returns it wherever it sits in the
  file: `<!-- always -->` on the line directly above a heading. Over the read
  ceiling `skill_view` returns a skill's opening sections plus an index of the
  rest, so position in the file decided what a model actually read — and a rule
  written into a large skill's tail was never seen unless the model thought to
  ask for that section. `senior-unilp-manager` is 44k characters against a 10k
  ceiling, and two merged fixes wrote their rules past the cut; neither reached
  the model, and the next run repeated both mistakes. Pinned sections come out
  of the same ceiling rather than adding to it — at most half of it, with the
  opening taking what is left — and the index marks them as already shown.
  `skill_view.outlined` is now logged at INFO with a `pinned` count, because it
  is the only event that says most of a skill did not reach the model. Pinning
  governs what one `skill_view` call returns; what survives into later turns is
  the transcript's business, fixed separately in #334. (#332)

### Fixed

- A tool may now declare the ceiling its own results are persisted under, and
  `skill_view` sets one from `[skills].max_skill_view_chars`. Every tool result
  was written to the transcript truncated to its first 2,000 characters, so a
  skill body read on one turn came back on the next as an opening that stops
  mid-sentence — and 40 of the 50 bundled skills are larger than that. A session
  read `senior-unilp-manager`, saw the pinned directory rule from #332 in an
  11,996-character result, and one turn later replayed 2,000 characters that did
  not contain it and wrote the files flat. Nothing downstream could recover it:
  the request builder compacts from what was persisted, not from the original,
  so the layer under no pressure at all — writing one SQLite row — was cutting
  harder, and more crudely, than the layer that has a budget to defend. The
  ceiling is resolved when a result is persisted rather than at registration, so
  it follows a config change, and a tool that declares nothing keeps the 2,000
  characters that suit volatile output. (#334)

- Web chat: copying an assistant message no longer prepends the collapsible
  reasoning block. `extractBubbleText()` cloned `.msg-body` and stripped only
  `.msg-actions` and `.msg-meta`, so the `Thinking` summary label — and the
  full reasoning body once the block had been expanded — landed in the
  clipboard ahead of the reply. `.thinking-block` now joins the strip list, so
  copy yields the reply text alone whether the block is collapsed or expanded.
  (#322)

### Changed

- The core system prompt was rewritten and is now gated by surface. Tool Call
  Style teaches parallel tool batches and a verify-with-tools bias instead of
  the no-op "wait for tool results" line, a new Task Execution block carries a
  persistence rule with an anti-stuck escape hatch and an explicit
  approval-denial boundary, and Safety gained irreversible/outward action
  confirmation, secrets handling, and the `<untrusted>` envelope convention
  with its coverage caveat. Reply Tags, Messaging and Reactions now render only
  when at least one channel adapter is configured, and Silent Replies only for
  sessions that can receive internal system events, so a pure Web UI/CLI
  gateway no longer teaches reply-tag syntax, emoji reactions, or a `NO_REPLY`
  sentinel it can never legitimately use — roughly 257 tokens saved per
  full-mode session. Both gates are boot-time or session-kind stable, so the
  cacheable base prompt does not churn. Section-level contract tests pin each
  block per prompt mode and tool set. (#336, #338)
- `senior-unilp-manager`'s monitor layout is now one `cron` call and one pinned
  section. "Files on disk for a monitor" became "Setting up a monitor", shrank
  from 4 238 characters to roughly 2 100 — the stage-add-move-repoint sequence
  it existed to explain is replaced by `script="senior-unilp-manager/{job_id}/
  tick.sh"` — and carries `<!-- always -->`, so it reaches the model whatever
  the read ceiling is. The rule that a monitor is a `script` job unless a model
  in the loop was asked for moved into that section for the same reason: it sat
  past the cut too, and the run that motivated this shipped an agent task the
  user had to correct by hand. (#332)
- `senior-unilp-manager` now defaults the ratchet monitor to a `script` cron
  job. "Wiring it to cron" leads with the `job_kind="script"` shape and states
  the rule outright: if the user did not say which shape they want, schedule
  the script job. `agent_turn` is documented as the explicit opt-in for when a
  model is wanted in the loop — to summarize or escalate in its own words —
  with its cost named, a full turn on every tick of a job that is almost always
  a no-op. `tick` already reconciles and fires in one process, so the script
  shape costs no model call, takes no `tool_policy`, and with `--alert-only`
  stays quiet on a healthy ratchet. Instructions only; no behaviour changed.
  (#325)
- `senior-unilp-manager` now has a file layout for the monitors it sets up.
  Every file a ratchet monitor needs — `tick.sh`, any helper the agent writes
  for it, any scratch the run keeps — lives under
  `~/.agentos/scripts/senior-unilp-manager/<cron_id>/` and nowhere else, so the
  mapping from job to files is one-to-one: delete the job, delete the
  directory. Previously the skill said only "a script under
  `~/.agentos/scripts/`", and each run invented its own names in a directory
  shared with every other skill's jobs, which left nothing that could be
  cleaned up when a mandate was disarmed. The skill now also says explicitly
  that mandate state is not part of that directory — the mandate JSON, the
  write-ahead log, and the lock stay under `$UNILP_STATE_DIR` /
  `$AGENTOS_HOME/state/unilp` / `~/.agentos/state/unilp` — and spells out the
  stage-then-repoint ordering, since a cron id does not exist until its job
  does, and the teardown that the layout is there to make possible: remove the
  job, then remove its directory. Skill instructions only; subdirectories under
  the scripts directory were already supported. (#326)

## [2026.8.17] - 2026-08-17

### Added

- The in-agent `cron` tool can name where a job announces. `add` takes an
  optional `delivery` object — `mode` (`origin`, `channel`, or `none`),
  `channel_name`, `channel_id`, `account_id`, `thread_id`, and `best_effort` —
  so "every weekday at 9, post the digest to the ops group" no longer has to be
  created in the chat that will receive it. Omitting `delivery` keeps the
  existing behaviour exactly: the job reports back to the calling conversation.
  The destination is validated when the job is saved rather than when it fires,
  so an unconfigured channel name, an AgentOS session key passed where the
  provider's chat id belongs, or a destination paired with a mode that cannot
  route to it are all refused with an error naming the problem — silently
  falling back to the calling chat is what made a misdirected job look like a
  working one. The `add` response echoes the resolved destination, and a clone
  given a `delivery` is redirected rather than inheriting the source's.
  Choosing a channel requires an interactive CLI or Web caller and a
  `session_target` other than `main`; webhook delivery and failure destinations
  remain CLI-, Web-, and RPC-only. (#310)
- `cron(action="update")` accepts `delivery` too, so moving an existing job's
  announcement is an edit rather than a rebuild. Refusing it left the model one
  route to "post that job to Telegram instead" — remove the job and add a
  replacement — which threw away the job id the user had just named along with
  its whole run history, and in practice the refusal message pointed at the CLI,
  the Web UI, and the RPC, none of which an agent in a chat can reach, so the
  same failing call was retried until the turn was interrupted. A repoint keeps
  the job's id, run history, `ws_topic` (so existing websocket subscribers stay
  attached), and failure destination, and applies the same gates as `add`:
  `mode='channel'` needs an interactive CLI or Web caller and a `session_target`
  other than `main`, the recipient is validated at save time, and a chat caller
  cannot repoint a job that already reports somewhere that chat cannot address.
  (#310)
- Sessions can be renamed. A new `sessions.rename` RPC sets (or clears) a
  session's `display_name`, and it is reachable from every surface:
  `agentos sessions rename <id> "<name>"` (`--clear` drops it), `/rename <name>`
  in CLI chat — gateway and standalone — and in chat channels, and
  click-to-edit on a row in the Web UI session list. `agentos sessions list`
  grows a `Name` column and a `--search`/`-q` filter that matches the name,
  key, subject, or model; `sessions.list` now ships `derived_title`, so the Web
  UI's existing name-aware filter works on real data. Names are normalized in
  one place (`agentos.session.naming`): whitespace collapses to a single line,
  control characters are dropped, the value is capped at 120 characters, and an
  empty name clears the label so the derived title takes over. Because renames
  resolve a target the same way `/resume` does, a session can be renamed by its
  current name instead of its full key — an exact name now beats a prefix
  match, so naming a session `agent` no longer collides with every session
  key. `--search` widens its fetch beyond `--limit` so it can reach older
  sessions, and names are Rich-escaped everywhere the CLI prints them, so a
  name containing `[/]` can no longer break `sessions list`. No migration is
  required — the `display_name` column already existed. (#248)
- Renaming reaches the Chat view itself. The header `⋯` menu gains **Rename
  session**, which edits the name in place — Enter saves, Escape cancels the
  edit without closing the menu, and an empty value clears the name. Once a
  session has one, the header chip shows the name instead of the key (the key
  stays in the chip's tooltip and in **Copy session key**), and the session
  switcher lists each renamed session by name with its key underneath. The
  switcher's search now matches the name and the derived title as well as the
  key, so a session is findable there by the label it was given — the same
  search behaviour the Sessions page already had. Agents can rename too: the
  new `session_rename` tool sets or clears the name of the session it is
  running in — and only that one — so "call this one X" works as a prompt. It
  shares the `agentos.session.naming` normalizer with every other rename path,
  and reports rather than silently succeeding when storage cannot persist the
  change. (#248)

### Fixed

- The in-agent `cron` tool can now edit a job instead of replacing it. Asking
  the agent in chat to change a scheduled job's prompt — or to "clone this one
  but …" — used to leave it no strategy but `add` a new job and `remove` the
  original, which deleted the job the user wanted to keep and reset every
  setting the re-create did not name: an `agent_turn` fell back to `reminder`,
  a job pinned to `Asia/Bangkok` moved to UTC, its tool policy was dropped,
  and its output started landing in the current chat instead of the channel it
  reported to. The tool gains `action="update"` (patch in place, keeping the
  job id), `action="get"` (the full record — kind, tz, schedule, session
  target, delivery, tool policy, wake mode, timeout, script fields), a
  `clone_from` parameter on `add` that inherits every setting of the source and
  overrides only what is passed, and a `name` parameter so a job's display name
  no longer has to be its prompt. Jobs carrying a script or
  `tool_policy.elevated` stay operator-only to clone or update, a channel
  caller cannot clone or rewrite a job that reports to a destination its own
  chat cannot address, and `action="get"` names a webhook's host without
  disclosing the URL path or token. (#309)
- Rescheduling a one-shot cron job onto a recurring expression no longer leaves
  `delete_after_run` set, which made the edited job delete itself after its
  first fire. Converting a job away from `agent_turn` now drops a stranded
  `tool_policy.elevated` instead of persisting a combination `cron add` refuses
  to create, and a `tool_policy` sent alongside a kind change is validated
  against the new kind rather than the outgoing one. All three are in
  `SchedulerOps.update`, so the `cron.update` RPC and the Web UI edit flow get
  them too.

## [2026.8.15] - 2026-08-15

### Added

- A built-in Tavily provider joins the `web_search` backends. It is a runtime
  provider like `brave` and `duckduckgo` — not a skill-only engine — so
  selecting `tavily` and setting `TAVILY_API_KEY` is all it takes; onboarding
  offers it alongside the other keyed providers, and the key is redacted in
  logs and transcripts like every other credential.
- The Web UI now shows a "new release available" banner, closing the gap with
  the CLI, which has warned about outdated installs for several releases. An
  `updates.check` RPC method reports the running version, the latest version on
  PyPI and a `up-to-date` / `outdated` / `offline` status; the console renders
  the banner only on `outdated`. The check reuses the CLI's cached PyPI state
  with its own `webui` slot, so the browser does not add PyPI traffic beyond
  the existing interval, and it stays silent when `AGENTOS_NO_UPDATE_NOTICE=1`
  is set or `updates.notify` is off. `pypi_client` and `version_utils` moved
  from `agentos.cli` to `agentos.compat` so the gateway can use them without
  importing the CLI.
- Gmail/GitHub-style navigation chords land in the Web UI: press `g`, then a
  destination key within 1.5s, and every sidebar view is reachable from the
  keyboard. The prefix re-arms on a repeated `g` and is cancelled by Escape or
  any held modifier; each chord closes the mobile drawer and moves focus to the
  main content region. The `?` cheat sheet renders multi-step chords through
  the `t()` seam, and `docs/web-ui.md` documents the full set.

### Fixed

- The per-message hover toolbar (copy / regenerate / edit) could not be
  clicked. It sits in the outer gutter, outside the `.msg` box that carries the
  `:hover` state, so crossing the 8px margin dropped the hover and faded the
  buttons out — while the reveal animation slid them away from the incoming
  pointer. A transparent bridge pseudo-element now makes the hit region
  continuous and the `translateX` reveal is gone. The bridge is suppressed on
  narrow viewports and under `hover: none`, where the toolbar is already in
  normal flow.
- `x_search` could hand a single attempt a timeout slightly larger than the
  whole budget it was meant to fit inside. The per-attempt timeout came from
  `deadline - time.monotonic()`, and on a coarse clock (Windows resolves
  `monotonic()` to ~15.6ms) both reads land in the same tick, so the expression
  collapses to a rounded `(t + total) - t` that can exceed `total`. The
  per-attempt timeout is now capped on the total budget as well, so the
  invariant holds at any clock granularity.

## [2026.8.13] - 2026-08-13

### Added

- A bundled `poolsdotfun-token-launcher` crypto skill launches a token on
  pools.fun through the `PartyFactory` on Robinhood Chain (4663) and manages the
  creator fees on the `PartyLocker` afterwards. A launch is one irreversible
  transaction: it CREATE2-deploys a fixed-supply ERC20 with no owner and no mint
  function, opens a SushiSwap V3 pool at the 1% fee tier, and mints the whole
  supply as a single-sided full-range position whose LP NFT goes to the locker
  permanently — the launcher never holds it. The chain and RPC endpoint are
  built in, so there is nothing to configure beyond `POOLSFUN_PRIVATE_KEY`.
- The skill separates reading from signing. `pools_read.py` quotes cost, opening
  price and pool state, simulates a launch and mines a launch salt using only a
  `--from` address; `pools_write.py` is the only script that can sign. A launch
  plan is hashed, so the transaction that broadcasts is provably the one that
  was quoted.
- `PINATA_JWT` is optional and needed only to attach a token image. It is
  deliberately not declared as a skill requirement, so a launch without a logo
  still works on a machine where Pinata was never configured.

### Fixed

- The launcher can now find a logo the user attached in chat. Chat attachments
  arrive in two shapes — staged to disk under a sha256 name, or inlined as
  base64 in the transcript — and the skill previously looked only at the media
  directory, so an inlined image was missed and a stale disk blob could be
  uploaded in its place. A `find-image` read command now resolves the image from
  the transcript first, materializes it, and warns when the only candidate is
  older than the request.

## [2026.8.12] - 2026-08-12

### Added

- The Web UI now shows the model thinking. Reasoning arrives as a typed
  `ThinkingDeltaEvent` from the Anthropic, OpenAI-compatible and Ollama
  providers — including models that emit `<think>` tags inline, split back out
  of the text stream as it arrives — and renders as a live collapsible block
  that folds itself the moment the reply text starts. A fresh block opens per
  reasoning round, so mid-turn work stays visible rather than being appended to
  the first one. History carries a `has_thinking` flag so a reloaded thread
  still offers the block. `control_ui.show_thinking` (default true) gates the
  whole surface.
- Thinking is web-only by construction. It travels on a `session.event.thinking`
  emit path and a CONTROL_ONLY `chat.thinking` RPC, so channel adapters never
  receive it — reasoning is not something to page a Telegram or Discord thread
  with.
- The chat composer now carries a route picker, so choosing which model answers
  no longer means remembering a slash command. It lists the text tiers your
  `[agentos_router]` config actually defines — labelled with the model each
  resolves to, e.g. `c1 · gpt-5.6-luna` — plus `Auto`, which hands routing back
  to the Pilot Router and reports the tier it last chose (`Auto · c2`) so
  automatic routing stays legible. The pin is read back from the gateway over a
  new `router.hold.get` RPC rather than mirrored in the browser, so a reload
  shows the pin that is really in force and a pin set from `/c3` and one set
  from the picker agree. With no Pilot Router configured the control is disabled
  rather than hidden, keeping the composer from reflowing when the router is
  toggled.
- The picker is a searchable list, so the choice is not limited to the four
  configured tiers: it also offers every model of the active provider, and
  `/use <model-id>` does the same from a slash command on web, TUI and channels.
  A directly-named model rides on the default tier, inheriting the thinking
  level and pricing baseline that live on a tier and not on a model id — which
  also keeps the router step's `tiers[hold.tier]` lookup valid. Only the active
  provider's models are offered: every turn runs through the single configured
  `llm.provider` (a tier's `provider` field is metadata, not a client selector),
  so anything else is refused when chosen rather than failing on the next turn.
  `/use` is a new verb rather than an argument to `/model`, whose argument
  already filters the listing. Only models the provider publishes in its
  catalog can be pinned — on OpenCAP that is the bare canonical ids, not the
  namespaced `<upstream>/<model>` aliases its inference endpoint also answers to.
- The router-fx strip is suppressed while a tier or model is pinned. It exists
  to show the router weighing candidates and settling on one; a pin decides the
  route up front, so the animation was dramatizing a deliberation that never
  happened and restating the composer's own picker every turn. It returns the
  moment routing goes back to Auto.
- A pin now withdraws the model's own `router_control` tool for the duration,
  along with its target menu in the system prompt. The user's choice already
  outranked the model inside the router step; leaving the lever on the surface
  only invited calls that could not take effect and paid tokens to describe
  them. Holds the model installs for itself are unaffected — hiding the tool on
  its own hold would strand a session on a transient escalation.

### Changed

- **Breaking:** a tier pin set by a user is now sticky. `/c0`…`/c3` — in the Web
  UI, the TUI, and every channel — hold until `/auto` clears them instead of
  lapsing after ten idle minutes. A pin is a standing instruction, and a
  selection that silently reverted would have made the new composer control lie
  about what is running. The practical consequence is a bill: pin `/c3` and
  forget, and every later turn keeps paying for `c3` until someone runs `/auto`.
  Routing the model chooses for itself mid-turn is unchanged and still lapses on
  its own. Two things still outrank a pin, both pre-existing: image turns are
  routed to a vision tier before pins are consulted (the Web UI flags such a
  turn), and a pinned turn skips the large-context tier floor, so it fails at
  the provider rather than being upgraded if the conversation outgrows the
  pinned model's context window.

### Fixed

- A hub skill whose `SKILL.md` renames itself no longer renders as a local one.
  The lockfile is keyed by the install directory but was read back by the name
  the frontmatter declares, and published skills do rename themselves — hub
  `ytdlp-transcript` ships a manifest named `youtube-transcript`. The lookup
  missed, so an ordinary hub install appeared under "Your local skills" with no
  source, no version, no scan facts and neither a Remove nor an Update button,
  the same wrong row reaching `agentos skills list` and the agent's
  `skill_list`. Entries now join by the resolved path they already record,
  falling back to the name for entries written before `path` existed. The
  removability guard read the manifest name too and so reported a removable
  install as an orphan; `skills.uninstall` and `skills.update` — and the CLI's
  no-gateway uninstall path — now translate to the install key the same way.
  The wire contract is unchanged and existing installs heal themselves: no
  lockfile migration, no re-install.
- OpenCAP and Bankr routes reported `supports_reasoning=False` for every model,
  which silently no-oped a tier's `thinking_level`.

## [2026.8.11] - 2026-08-11

### Added

- A built-in `x_search` tool searches X (Twitter) through xAI's server-side
  search on the Responses API, returning a synthesized answer with citations
  rather than the ranked pages a web search provider returns — so it is its own
  tool, not a `web_search` backend. It joins `group:web`, so denying that group
  also cuts the route to `api.x.ai`, and it is allowed for cron agents next to
  `web_fetch`/`web_search` because it is read-only. Visibility follows the
  `image_generation` pattern: an install with no xAI credential never pays the
  tool's schema on a provider call. Retries are deadline-aware —
  `timeout_seconds` bounds one attempt and `total_timeout_seconds` the whole
  call — and `base_url` must be HTTPS and is refused if it resolves to a
  metadata endpoint. `x_search` bills xAI directly and does not appear in
  `agentos cost`. Configure it at `[x_search]` with hot-apply, from the Setup
  page, or with `agentos configure x-search`. (Fixes #277)
- SuperGrok and X Premium+ subscribers can now sign in to xAI instead of pasting
  an API key, which is the only way to spend a subscription on `x_search` — xAI
  sells API credit and subscriptions separately, and a subscriber holds no key.
  `agentos auth login xai` runs the device-code flow, tokens land in
  `~/.agentos/auth.json` (0600) and refresh themselves, `agentos auth status`
  reports the login without printing a token, and `agentos auth logout xai`
  forgets it. OAuth is preferred over `XAI_API_KEY` at call time, and
  `credential_source` says which one ran. Discovery and inference origins are
  pinned to HTTPS on `x.ai`/`*.x.ai` on both the login and refresh paths, a
  `403` on refresh is reported as a tier gate rather than a re-login prompt, a
  terminal refusal quarantines the dead tokens, and refresh is serialized by a
  lock because xAI's refresh tokens are single-use. The Setup page can drive the
  same flow without blocking, over a split `start`/`poll` pair, and offers
  "Sign out of xAI" once signed in; the device code never crosses to the
  browser. Signing out forgets local tokens only — nothing is revoked at xAI,
  and `x_search` falls back to `XAI_API_KEY` if one is set.
- Every Web UI view now resolves its copy through the i18n seam. The shell and
  all sixteen views — chat, setup, config, settings, agents, sessions, usage,
  skills, channels, mcp, cron and the rest — read from per-namespace catalogs
  instead of carrying hardcoded English, with an `I18N_MIGRATED` ESLint ledger
  guarding each migrated file against regressions. Two rules back it:
  user-facing copy must come from `t()`, and `t()` must be called at render
  time, since a module-scope call freezes the locale at boot. Catalogs are
  registered per namespace so a view's copy stays out of the entry chunk,
  numeric placeholders format through `Intl.NumberFormat`, and malformed locale
  tags are rejected at registration rather than throwing later in `tPlural()`.
  The visible language is unchanged. (Fixes #138, #257, #258, #259, #260, #261)
- Translation requests now route to the cheapest tier. The router scores
  reasoning difficulty rather than task type, so an ordinary "translate this"
  landed on `c1` even in English — and because the Pilot corpus is English-only,
  the same request drifted a tier in either direction depending only on the
  language it was written in: measured against the English baseline, `trivial`
  moved from `c0` to `c1`/`c2` in 13 of 14 languages, while a genuinely hard
  request in Chinese, Japanese, or Thai *dropped* to `c1`. A deterministic
  detector now recognises a translate verb in the first or last paragraph of a
  turn across English, Vietnamese, Chinese, Japanese, Korean, Thai, Indonesian,
  French, Spanish, German, Portuguese, Russian, Arabic, and Hindi, and caps the
  turn at `agentos_router.translate_ceiling_tier` (default `c0`; set
  `translate_ceiling_enabled = false` to turn it off, or pick the tier in the
  setup wizard's **Translation cap** field). Every detected translation is
  capped, extras and all — a complaint upgrade, the large-context floor, and a
  programming language named as the target ("translate this Python module to
  Rust", a request to write code) are the only things that override it. Verb
  matching is word-bounded and guarded against overloaded stems, so Vietnamese
  `giao dịch`/`dịch vụ`, English "address translation bug", and Thai `แปลก` are
  not mistaken for translation work.

### Fixed

- Streaming channels show the typing indicator again while the model is still
  thinking. Since Telegram gained `send_streaming` its stream policy resolved to
  `adapter_stream`, which suppressed the indicator for the whole turn — and
  nothing can be streamed before the first token, so a user waiting out model
  latency and tool calls saw nothing at all. Telegram and Discord now type until
  the first chunk reaches the chat and drop the indicator the moment it lands,
  rather than either suppressing it for the run or letting it flicker back under
  a message that is already being edited. `typing_final` and `final_only`
  adapters are unchanged. (Fixes #255)
- External links in the Web UI transcript open in a new tab instead of replacing
  the chat, and a rejected sign-out is reported as a sign-out failure rather
  than "Sign-in failed" — both paths used to render through one label, pointing
  the operator at the wrong thing right after a successful sign-in.
- Writing the auth token store no longer fails on platforms without POSIX mode
  bits.

## [2026.8.9] - 2026-08-09

### Added

- Telegram replies now stream: AgentOS posts one message and edits it as the
  answer arrives, instead of showing a typing indicator for the whole run and
  then dropping the finished answer in at once. Edits are throttled to
  Telegram's stricter rate limit, answers longer than 4096 characters roll over
  into a follow-up message, and a burst of `429`s degrades to a single final
  send with the full text intact. Adapters that implement streaming (Slack,
  Discord, Telegram, Microsoft Teams) now declare the `streaming` capability, so
  the manifest and the Channels page reflect what they actually do.
  (Fixes #141)

### Changed

- The seven bundled GMGN skills now declare `category: crypto`, so the Skills
  page files them under **AgentOS Crypto Skills** instead of "AgentOS Normal
  Skills", and each card and detail dialog wears the GMGN mark badged with that
  skill's own emoji rather than the generic package glyph. The mark is chosen on
  `provenance.origin` behind the same shipped/bundled gate as the group itself,
  so a local drop-in cannot mint it, and it ships with the client, so no card
  fetches a remote image. Skill names are unchanged. (Fixes #246)
- A model's price, context window, max output and image support are now declared
  once, in `agentos.model_registry`; the pricing table, the catalog's window
  fallbacks and the router tier defaults are derived from it instead of
  restating it. Bumping a tier default used to mean editing four or five files
  by hand with nothing checking that you did — and because both lookup tables
  fail open in opposite directions, a forgotten entry produced a plausible wrong
  number rather than an error. Shipping a tier default whose model is not
  declared now fails at import. No prices or windows change. (Fixes #140)

### Fixed

- Shell workspace lockdown no longer misses a redirection whose operator has no
  whitespace around it. `echo x>/etc/passwd` and `cat<in>/etc/x` used to parse as
  having no write target at all, because the scan required a space or
  start-of-string before `>`; the same anchor bug was in the `tee` parser. File
  descriptor duplications (`2>&1`, `>&2`, `2>&-`) are blanked before the scan, so
  dropping the anchor does not turn every `2>&1` into a write to a file named
  `1`. (Fixes #197)

## [2026.8.7] - 2026-08-07

### Fixed

- Switching from a cloud LLM provider back to a local one no longer disables the
  router or leaves it pinned to the cloud provider's tier profile. (Fixes #189)
- Gateway boot and `agentos doctor` now warn when the bundled React Control UI is
  older than the frontend sources in a checkout (`gateway.control_ui.dist_stale`),
  instead of reporting a clean bill of health while serving a stale web UI. The
  warning is advisory and never gates readiness — source mtimes are a hint, not
  an oracle. Wheel installs ship no frontend sources and are never flagged.
  (Fixes #200)

### Added

- Onboarding remembers a per-provider profile when you switch LLM providers and
  restores it when you return: the model, the non-secret connection settings
  (`base_url`, `proxy`, `api_key_env`, `max_tokens`, `thinking`, provider
  routing), and that provider's router slice (enabled, tier profile, tiers you
  authored, Smart Routing judge target). Install-wide router settings —
  `strategy`, `default_tier`, the Pilot thresholds, judge tuning — stay global
  and are never reverted by a switch. Machine-written tier tables are re-derived
  rather than frozen, so upgrades still move you onto the current recommended
  models. Credentials are never copied into a profile. See
  [docs/configuration.md](docs/configuration.md). (Refs #188)
- Token price charts render inline in Web UI chat. An artifact published as
  `application/vnd.agentos.chart+json` draws as an interactive candlestick chart
  in the transcript instead of a download chip, and both `gmgn-market` and
  `gmgn-token` ship the converter that emits one alongside their text summaries.
  A readout strip above the canvas carries the hovered candle's time, OHLC,
  volume, and close-against-open as a signed percentage at the payload's own
  precision. The chart rides the existing artifact seam, so history replay
  redraws it with no separate path; `lightweight-charts` loads dynamically and
  never enters a chat that has no chart. Payload strings are attacker-controlled
  on-chain metadata and reach the DOM only through `textContent`. See
  [docs/artifacts-and-media.md](docs/artifacts-and-media.md) for the contract a
  skill has to meet to publish one.
- The Web UI has one keyboard shortcut registry and a `?` overlay that lists
  every binding. Components declare a shortcut instead of attaching their own
  document listener, so the editable-target and overlay guards live in one place
  and dialogs register themselves as layers rather than being matched by a
  hardcoded selector list. Combos match on both `e.key` and `e.code`, and the
  New chat tooltip renders the right keycaps per platform instead of a hardcoded
  `⌘⇧O`. The sheet loads lazily. (Closes #137)
- Agent settings → Router Tiers picks tier models from a catalog instead of
  free text. The provider cell is a read-only chip — requests always go through
  `llm.provider`, and save writes it on every tier — while the model cell is a
  combobox over the union of the live `models.list` catalog and the shipped
  `onboarding.catalog.routerProfiles`, so neither an offline install nor a
  provider the gateway has no catalog for produces a false warning. The image
  tier is offered only vision-capable models. Save warns and never blocks, and
  distinguishes an unknown id, an image tier pointed at a model with no vision
  capability, and having no catalog to check against. Context window and price
  per 1M render under the entered model. (Closes #142)

### Documentation

- `features/skills.md` and the tools reference now name the mimes that render
  inline and link to the artifact contract, so a skill author can find out that
  publishing one mime rather than another is the difference between a chart and
  a download chip. Both chart sections say to keep `--output` a bare filename,
  since `publish_artifact` only accepts files under the active workspace.

## [2026.8.6] - 2026-08-06

### Added

- A cron job can run a script instead of a model turn. `--job-kind script`
  makes the script the job: its stdout is delivered verbatim, empty stdout is a
  silent tick, and a non-zero exit delivers the error and fails the job so a
  broken watchdog cannot be mistaken for a quiet one. `--job-kind agent_turn
  --script` runs the script first as a collector — its stdout is prepended to
  the prompt as a `## Script output` block, and a tick that prints nothing (or
  ends with `{"wakeAgent": false}`) skips the turn before the session is
  touched, leaving no session row, transcript line, or model call behind.
  Scripts resolve inside `~/.agentos/scripts/`; absolute paths, `~`, `..`, and
  symlinks out of it are refused, and arguments are exec'd as argv, never handed
  to a shell. Scheduling one requires an interactive CLI or Web caller — the
  in-agent `cron` tool refuses it from a chat channel. (Refs #219)
- New bundled skill `cron-watchers` ships the three script jobs everyone writes
  first — an RSS/Atom feed, a JSON endpoint, and a GitHub repo — each following
  the contract the scheduler expects: print what is new, print nothing when
  nothing is new, exit non-zero on a real failure. Deduplication state lives in
  `~/.agentos/state/cron-watchers/<name>.json`, outside the scripts directory,
  and the first run reports nothing by default. (Refs #219)
- `agentos cron output <job-id> [--run <run-id>]` and the `cron.runOutput` RPC
  read one run's output in full; the in-agent `cron` tool gains
  `action="runs"`, so "what did the watcher report?" is a question the model can
  look up instead of invent.
- `senior-unilp-manager` can open the pool a position lives in.
  `lp_write.py create-pool` initializes hook-less Uniswap v4 pools —
  `hooks` is pinned to `address(0)` with no flag to change it, a dynamic fee is
  refused, an odd fee/tick-spacing pair needs `--allow-odd-tier` because `pools`
  only searches the vanilla tiers, and an already-initialized pool prints its
  poolId and exits without planning. The starting price can never be corrected
  afterwards, so the plan table prints tick, `sqrtPriceX96`, and the price in
  both directions under a banner saying so. selftest goes 695 → 716 assertions.
- `tick --json --alert-only` lets a `senior-unilp-manager` ratchet cron stay
  quiet. A tick that found nothing still prints the whole payload — the run
  history keeps it — but ends on `{"wakeAgent": false}`, which
  `has_actionable_output()` reads as "no news": the run succeeds and nothing is
  delivered. A tick that fired, adopted a landed fire, halted, was rejected,
  expired, or built a plan on a dry run is delivered as usual, and
  `NEEDS_ATTENTION` deliberately alerts on every tick — it is a terminal state,
  so filtering on the action alone would silence the one alarm that must never
  go quiet. (Closes #234)
- `lp_read.py price --tokens` is documented (SKILL.md §6b), with the rule to use
  it rather than deriving a price from a pool — a session derived a token's
  price from a zero-TVL dust pool, was off by 3×, and that number would have
  become the permanent starting tick of a new pool. (Refs #228)

### Fixed

- A bad cron delivery target is rejected at save time instead of failing every
  run. `validate_channel_target` refuses an id beginning with a session-key
  prefix (`agent:`, `cron:`, `webchat:`, `session:`) and requires an integer or
  `@username` for Telegram, suggesting the id that would have worked; `cron.add`
  and `cron.update` then ask the adapter itself via `TelegramChannel.probe_target`,
  where only a definite "no" blocks the save. The new `channels.deliveryTargets`
  RPC lists each channel's paired DMs and configured group chats, so the Web UI
  renders Recipient as a dropdown with `Enter manually…` as the escape hatch.
- A cron run record now carries *why* delivery failed. `DeliveryReport.channel_detail`
  turns one line of "delivery failed" into "delivery to telegram failed: Bad
  Request: chat not found" in `agentos cron runs`, and an exception escaping the
  channel leg reports its type instead of vanishing into `asyncio.gather`.
- `structlog` events reach `~/.agentos/logs/debug.log`. Half this codebase logs
  through `logging.getLogger` and half through structlog, and only the first half
  was written to the file — the missing half included every `delivery.*` warning.
- A cron run's output is stored whole. `clamp_run_output` replaces the scattered
  `[:500]` slices that truncated a script job's stdout on the way into the
  database; `preview_summary` is what the delivery layer and the run list get,
  and the Web UI's expanded row fetches the full text lazily.
- The "→ Chat" button no longer leads to "Could not load chat history." Each run
  reports `chatAvailable` and the button is hidden when it is false — script jobs
  never create a session, and isolated agent sessions are reaped after 24h — while
  `chat.history` answers an empty transcript for a missing cron session instead of
  raising.
- The session reaper is paged. `list_sessions()` returns the 100 most recently
  updated sessions — precisely the ones that are *not* expired — so expired
  isolated cron sessions were never reaped on a busy store.
- A script job's output no longer vanishes. Several skips in the delivery chain
  encode "the run already wrote this into the session", which holds for an agent
  turn but not for a script, which has no turn: a job with `sessionTarget=current`
  from webchat was reported delivered without a byte being written, and a job
  bound to the chat its run *is* was skipped on `origin == session_key`. A
  `cron add --script` from the CLI, which genuinely has nowhere to write, now
  reports `no_session_target` rather than a bare `skipped`.
- A cron tool refusal reaches the model. Cron raises plain `ToolError` in ~30
  places with field-naming messages that `envelope.py` discarded, so a call
  carrying `tool_policy.elevated` on a script job came back as "received an
  invalid argument" followed by seven retries that dropped the required
  `schedule` field. Cron's refusals are `SafeToolError` now, and `job_kind='script'`
  + `tool_policy.elevated` is rejected up front, naming the field. (Refs #228)
- A quoted script path is unwrapped before it is stored. A model passes
  `script='"watch-memory.sh"'` often enough that it is the first thing that
  happens; the job saved cleanly and failed on its first tick. (Refs #219)
- `/reset` clears the visible conversation on web and CLI. `sessions.reset` keeps
  the session key and only rotates `session_id`, so the transcript on screen
  stayed put, which reads as "nothing happened". The Web UI clears on
  `session.epoch_changed`, which covers the typed `/reset`, the slash menu, the
  SessionChip button, and a reset issued by another client; the CLI gains
  `ChatApplication.clear_screen()`, which drops scrollback too.
- Two `senior-unilp-manager` doc commands were unrunnable — `python3 <S>/ratchet.py`
  reads as a redirect from a file named `S` in a shell — and the cron examples
  cannot use `$S` at all, since a cron job runs in a fresh isolated session. Both
  now spell out `{baseDir}/scripts/ratchet.py`. (Refs #228)

### Changed

- The cron surfaces say "no LLM" instead of "no model", and `agentos cron runs`
  grows Delivery and Output columns.

## [2026.8.5] - 2026-08-05

### Added

- The `senior-unilp-manager` skill can run an unattended take-profit ratchet on
  a one-sided Uniswap v4 position. `ratchet.py` arms a mandate that, at fixed
  milestones measured against the **original** principal, exits the position,
  keeps the converted side as realized profit, and redeploys only the
  unconverted remainder into a narrower range running from the current price to
  the original far edge. A fire is a single `modifyLiquidities` — DECREASE →
  BURN → MINT → TAKE_PAIR with no SETTLE leg — so Permit2 is never involved and
  there is no window holding loose tokens and no position; the burned NFT is a
  boolean witness that the fire landed, which makes unattended recovery a lookup
  rather than a guess. Authorization does not go through `--confirm`:
  `MandateAuthorization` is keyword-only, is never passed by `main()`, is
  `isinstance`-checked, and refuses to construct once `_ARGV_ENTRY` is set, so
  the CLI cannot build one. Each fire is re-checked against the pinned chainId,
  PositionManager, poolId, tokenId, signer, recipient, slippage floors,
  milestone index, the fixed far edge, a re-derived near edge, and a zero cap on
  the harvested currency. State lives outside the price cache under
  `$AGENTOS_HOME/state/unilp` as a write-ahead log plus a materialized view,
  fsynced and 0600, with `flock` on a separate file. Arming the same position
  twice is now idempotent for identical terms and refused — naming the differing
  field — otherwise; uniqueness is a scan, because `mandate_id` hashes `label`
  and two labels produced two mandates each intending to burn the same NFT.
  Not yet rehearsed on chain: the combined unlock has never been sent against a
  hooked pool, and SKILL.md marks a dust rehearsal as required before the first
  broadcast.
- The Skills page can pin a run to a skill without retyping its name. Each
  installed skill card carries a `Use` button next to `View details`, and the
  detail dialog gains `Use in chat`; both navigate to Chat with the composer
  pre-filled with `use skill <name>\n`, focused with the caret at the end.
  Nothing is sent and the current chat session is kept — the user writes the
  request underneath. The prefill travels as a one-shot `?prompt=` query param
  that ChatPage reads once on mount and `persistSession` strips, so a reload or
  a shared link does not re-inject it; control characters other than newline are
  dropped and the value is truncated at 2000 characters.
- A cron job's ID is visible in the web UI. It was CLI-only despite being the
  handle every `agentos cron …` command takes; it now renders as the first meta
  row on each card, shortened to head+tail, with a copy button for the full
  UUID.

### Fixed

- Cron cards no longer spill over the neighbouring column. A session key like
  `agent:main:telegram:direct:1245463966:new:59f2` has no break opportunity (a
  colon is not one, per UAX-14), so its min-content width equals its full
  rendered width, and three boxes between the grid track and the text — the
  `MotionListItem` grid item, the `<dl>` row, and the `<dd>` flex item — were
  unable to shrink, widening the card box itself before `overflow: hidden` could
  clip anything. All three get `min-width: 0` and the value truncates with an
  ellipsis, keeping the full string in the DOM and on `title` so it stays
  hoverable and greppable. The prompt row wraps instead
  (`overflow-wrap: anywhere`) so an unbroken contract address does not widen the
  card either.
- A cron job storing an unknown tool profile is now rejected at write time
  instead of dying on every firing. `{"profile": "default"}` — no such profile
  exists; `_TOOL_PROFILES` holds coding, full, memory_only, messaging and
  minimal — stored cleanly and then failed ~50 ms into each run, before the
  agent turn started, until the scheduler auto-paused the job after three
  consecutive errors, with no trace but a run record the operator had no reason
  to look at. `normalize_tool_profile` canonicalises the name or raises listing
  the ones that exist, and `SchedulerOps` plus the `cron` RPC call it before
  storing, mirroring how `elevated` is already handled. The read direction stays
  tolerant on purpose: rows carrying a bad profile already exist, and `cron
  list` has to render them or the broken job could not be found and deleted. The
  tool schema now names the valid profiles, since the model that created this
  job had no way to know them.
- A cron job no longer fails forever once the chat it was created from is
  replaced. The web UI stamps `originSessionKey` onto every reminder job while
  forcing its target to `isolated`, and reminder is the default payload kind for
  a new job — so jobs that never asked to be bound to a session still carried
  one. At fire time the delivery chain mirrors the result into that session, and
  the mirror called `append_message`, which raises `KeyError: Session not found`
  for a session that no longer exists. That surfaced as `forward_failed`, and
  because `best_effort` defaults to off — and its checkbox is only rendered for
  channel and webhook delivery, never for the `none` mode this path runs under —
  the run was marked failed with no way to opt out. Both webchat paths are
  covered: the `none`-mode mirror above, and the `mode=ORIGIN` +
  `channel=webchat` config the cron tool synthesises from the live ToolContext
  whenever the agent schedules something mid-conversation — neither destination
  was picked by the operator, so neither should fail a run that already
  succeeded in its own isolated session. They now report a distinct
  `origin_gone` delivery status. The gateway forwarder looks the session up
  before appending and returns `False` when it is gone; forwarders returning
  `None` keep the previous "delivered" contract, and genuine channel delivery
  failures still fail the run. Channel-created jobs (telegram, discord, slack)
  were never affected: their delivery resolves to the chat, which outlives any
  session.

## [2026.8.3] - 2026-08-03

### Changed

- A `pip install use-agent-os` no longer resolves dependencies open-ended.
  Bounds now cover the rest of the base runtime list — `anyio`, `typer`,
  `rich`, `websockets`, `apscheduler`, `prompt-toolkit`, `questionary`,
  `pillow`, the document stack (`pdfplumber`, `pypdf`, `python-docx`,
  `python-pptx`, `openpyxl`, `reportlab`), the extraction stack
  (`beautifulsoup4`, `readability-lxml`), `yoyo-migrations`, `sqlite-vec`,
  `croniter`, `python-telegram-bot` — and the consumer-facing extras
  (`numpy`, `onnxruntime`, `tokenizers`, `tiktoken`, `jieba`, `mem0ai`,
  `weasyprint`), completing the first seven caps from 2026.7.30. A breaking
  major published in any of them can no longer reach a fresh install on its
  own. Each cap sits at the first release its upstream may break in, measured
  from `uv.lock`: the next major for a `>=1.0` project, and the next **minor**
  for a `0.x` one, where semver puts the breaking change. That distinction is
  load-bearing — `typer<1.0` against a locked 0.24.1 reads as bounded and is
  not, and `weasyprint<70.0` against a locked 68.1 was already letting an
  untested 69.0 into fresh installs. Bounds are targeted rather than blanket:
  `structlog` and `html2text` are CalVer, and `pyyaml`/`jinja2`/`cachetools`
  and peers have long-stable surfaces, so capping those would only make
  AgentOS harder to co-install. The rule and its exemptions are written down
  in CONTRIBUTING.md and enforced by
  `tests/test_packaging/test_pyproject_invariants.py`, which recomputes both
  boundaries from the lockfile — so a new dependency cannot ship unbounded, and
  a cap cannot drift off the rule, by accident. `dev` stays uncapped — it is
  contributor tooling pinned by `uv.lock`, not a consumer surface. (#153)

### Added

- Seven GMGN trading skills ship bundled under the **Trading** category on the
  Skills page: `gmgn-token`, `gmgn-market`, `gmgn-portfolio`, `gmgn-track`,
  `gmgn-holder-analysis` (read-only) plus `gmgn-swap` and `gmgn-cooking`
  (financial execution, `risk: high`). They are vendored from
  https://github.com/GMGNAI/gmgn-skills under MIT and drive the third-party
  `gmgn-cli` npm package, which AgentOS does **not** redistribute: each skill
  declares `requires.bins: [gmgn-cli]` and `requires.env: GMGN_API_KEY`, so
  they list as "Needs setup" with an `npm install -g gmgn-cli` hint until an
  operator installs the CLI and supplies their own key. Gated out of the model
  prompt until then, exactly like `senior-unilp-manager`.

### Fixed

- Shipped Pilot Router tier defaults resolved against static tables that had no
  entry for them, and both tables fail open without logging: pricing falls
  through a `startswith` scan to whatever shorter prefix matches first (or a
  generic $3/$15), the catalog falls through an exact-key miss to a generic
  200K context / 16K output. `glm-4.7-flashx` was estimating at the generic
  default, and seven ids — including `anthropic/claude-opus-5`, the OpenRouter
  c3 default, whose bare spelling was listed at 1M/128K — were sizing turns
  against generic limits. Every tier default now carries an explicit entry in
  both tables, enforced by a test that walks all router tier profiles.
- OpenCAP cost estimates silently used a different gateway's rate sheet after a
  single failed boot fetch. The price cache was seeded exactly once, only when
  the configured provider was OpenCAP, and never refreshed — so one timeout
  meant every estimate for the life of the process came from the shared static
  table, which carries Bankr rates running 3-5x below OpenCAP's own. The cache
  now refreshes on a TTL and refetches when it is cold, mirroring the existing
  OpenRouter live-pricing path, with a shorter negative cache so an unreachable
  catalog costs one bounded attempt rather than one per lookup. When an
  estimate does fall back to the static table it is logged once per model, so a
  substituted number is no longer indistinguishable from a catalog-backed one.
  Set `AGENTOS_OPENCAP_LIVE_PRICING=0` to disable the refresh.
- Asked to install a bundled skill that was only unconfigured, the agent
  searched a community hub instead. A skill declaring `requires` is dropped
  from the prompt until its binary and variables are present, so from inside a
  turn an installed-but-unconfigured skill is indistinguishable from one that
  was never installed — and a same-named catalog row installs into the managed
  layer, which outranks bundled and would have silently replaced the shipped
  skill for every session. Three changes close that path: the installer now
  refuses a first install that would shadow a bundled skill (overridable with
  `force`, and never blocking a reinstall or `agentos skills update` of an
  existing one); `skill_search_community` answers with an `installed_match`
  block, carrying what the local skill is missing and how to fix it, ahead of
  the catalog results; and the `agentos` skill documents both rules.
- `skill_view(name="agentos", section="Skills")` failed even though the skill
  documents skills at length — the material sat under bold labels, which
  `parse_sections` does not index. The six operation groups under **Common
  operations** are real headings now, so each can be read on its own.
- `agentos upgrade` shipped a stale React control UI on any install laid down
  from a local checkout. `scripts/install_source.sh` installs the directory
  itself, so uv's tool receipt records a *directory* requirement; `uv tool
  upgrade` then re-resolved that requirement and rebuilt the wheel from the
  working tree. The wheel bundles `src/agentos/gateway/static/dist/**`, but
  nothing in the upgrade path runs `npm run build` — so every upgrade
  re-packaged whatever browser bundle happened to be on disk. Python code moved
  forward, the web UI did not. `agentos upgrade` now installs the published
  release (`uv tool install --force --python <running> "use-agent-os[recommended]"`
  / `pipx install --force …`), whose wheel carries a control UI built and
  verified in CI. Installing a checkout stays with `scripts/install_source.sh`,
  the only path that rebuilds the bundle first; the command names it when it
  detects a checkout-backed install.
- `agentos upgrade` printed upgrade commands with the extras silently removed —
  Rich parsed the `[recommended]` in `use-agent-os[recommended]` as a markup
  tag and dropped it, so copying the printed command produced an install
  missing the ONNX embedding models and the pilot router.

### Security

- Durable memory ran its own three-pattern redaction rather than the shared
  scanner, so anything the small list missed was written to disk verbatim.
  `redact_memory_text` now goes through `redact_sensitive_text` — the full
  provider-prefix set — and does so with `force=True`, because
  `AGENTOS_REDACT_SECRETS=0` is an *egress* escape hatch and must not unmask
  what lands in durable storage. The keyword rule (`api_key`, `secret`,
  `token`, `password`) handles quoted values and leaves already-masked text
  alone instead of double-redacting it. The shared scanner also learned the
  remaining AWS key-id prefixes (`ASIA` temporary credentials, `ABIA`, `ACCA`)
  and now matches `Authorization` and `x-api-key`-family headers when the name
  or value is quoted — the JSON and dict spellings a tool result actually
  arrives in, which the bare `name: value` patterns walked past.

## [2026.8.2.post1] - 2026-08-02

### Fixed

- The release wheel guard allowed markdown only at a bundled skill's `SKILL.md`
  plus two force-included pptx references, so `senior-unilp-manager`'s
  `assets/v4-reference.md` read as a forbidden entry and the tagged Windows
  release job failed for v2026.8.2 — after the tag had already been pushed.
  `assets/` is where that documentation is supposed to live, and `SKILL.md`
  links it by `{baseDir}`, so stripping it shipped instructions pointing at a
  file that is not on disk. `agentos/skills/bundled/<skill>/assets/**` is now
  allowed; `references/` and stray top-level markdown stay forbidden. A
  real-tree test over the bundled skills fails PR CI instead of the tagged
  release job.
- Cron prompt safety rejected legitimate text: Unicode combining marks (used by
  Vietnamese and many other scripts) were treated as invisible characters and
  blocked. Combining marks are allowed again, while genuinely invisible marks
  stay blocked.

## [2026.8.2] - 2026-08-02

### Added

- A cron job may opt in to running shell-based skills. A cron turn runs under a
  read-only allowlist with `exec_command` hard-denied, so a job that was shown a
  skill could read its `SKILL.md` and never carry it out — nearly every skill
  body is a block of shell. Per-job `tool_policy` could not help, because the
  policy layer re-ORs the hard-denied set at the end and the elevated clamp
  excluded cron outright. The opt-in is stored as `tool_policy["elevated"] =
  "bypass" | "full"` on the column that already persists, so there is no
  migration and it inherits the "channel callers cannot set tool_policy"
  invariant. An opted-in job additionally gets `exec_command`, `write_file` and
  `edit_file`; `cron`, `message`, `agents_list`, subagents,
  `background_process`, `execute_code`, `apply_patch` and `git_commit` stay
  denied, and `"on"` is rejected because it skips the sandbox with no branch in
  the exec approval path. Elevation is refused on non-`agent_run` jobs, since
  the heartbeat loop builds its own read-only context and would silently drop
  it. Surfaced on RPC (top-level `elevated`), the CLI (`--elevated`,
  `--elevated-mode`, `--tool-policy`, plus a list column) and the Web UI (a
  warned toggle and a badge on the job card). Default cron routing is unchanged
  (#184).

- The `senior-unilp-manager` skill can now find and mint into Uniswap v4 pools
  that have **no hook**. It only ever LPs into pools that already exist, and it
  refuses hooked pools unless `--allow-hooked` — so hook-less was always the
  intended default, but on Base it was effectively unreachable: the only fast
  discovery path derived poolIds from a launchpad registry, which by
  construction requires a hook, and Base cannot serve the log scan that would
  find anything else. `pools --token <addr> --no-hook` now derives the poolId
  with `hooks` pinned to the zero address across the conventional fee tiers and
  confirms it in one multicall, so the question "does a plain pool exist for
  this token?" is answered the same way on every chain. `pool`/`mint` accept the
  PoolKey spelled out (`--currency0 --currency1 --fee --tick-spacing`,
  `--hooks` defaulting to none), which skips discovery altogether for any pool
  anywhere; the poolId is recomputed and must match, so a typo errors instead of
  addressing the wrong pool. The skill still never creates a pool.

- `[auxiliary]` configures the model for work AgentOS runs on its own behalf
  rather than as part of a turn — analysing an attached document, describing an
  image. Empty values reuse `[llm]`, so an install that never sets it is
  unchanged; point it at something cheap when those tasks do not need your main
  model. Per-task overrides live in `[auxiliary.tasks.<task>]` (`document` and
  `vision` today), because a text-only model cannot describe an image.

- The system prompt now names the developer tools that actually exist on the
  machine. An agent asked to run the tests reached for `pytest` and found out it
  was missing by running it and reading a shell error, which cost a turn and
  often started a repair for a problem that was never the task. The block is
  probed once per process and lives in the cached part of the prompt, so it is
  paid for once per session rather than once per turn. Only names are emitted,
  never paths. Turn it off with `[prompt] env_probe_enabled = false`.

- `agentos context` shows what every provider request carries before the
  conversation starts. Tool schemas dominate that overhead — about 7,300 tokens
  on a stock install, charged on every call in every turn — and nothing
  surfaced the number, so the only way to learn it was to write a script
  against the registry. The command breaks the cost down, lists the largest
  schemas, and prices each `[tools] profile` against the current one.

- `[tools] profile` is now documented. It already narrowed the tool surface
  sharply — `coding` costs 77% less than `full`, `messaging` 92% less — but it
  appeared in no example config, no doc page and no operator guide, so the
  largest available lever on per-request cost was undiscoverable. Because a
  profile is fixed for the session, narrowing it does not disturb the prompt
  cache.

- A turn that edits code and then answers "done" without running anything is
  now noticed. A passive ledger records which files a turn changed and whether
  a test, build or lint command ran *after* the last change; when the model
  stops on unverified edits the turn emits a warning naming the files and the
  omission. Evidence gathered before an edit does not count for it. Prose,
  data and config files are excluded — a README edit has nothing a test could
  exercise — and messaging surfaces are exempt, since answering a person in
  chat is not maintaining a checkout.

- New bundled skill `senior-unilp-manager`: read and manage Uniswap V4 liquidity
  on Base (8453) and Robinhood Chain (4663). Reads a token's pools with exact
  reserves and per-range market-cap bands, resolves which launchpad deployed a
  token and whether its LP is locked (Clanker v4/v4.1, Liquid Protocol,
  Bankr/Doppler), inspects positions, and mints / increases / decreases /
  collects / burns. Pure Python 3 stdlib over direct JSON-RPC — keccak256, the
  ABI codec, Multicall3, secp256k1 and EIP-1559 assembly are all in-tree, so the
  skill has no dependency beyond a `python3` binary. Every write is a dry run
  that prints a `PLAN_HASH`; broadcasting requires echoing that hash back with
  `--broadcast --confirm`, and the signature is recovered and checked against the
  signer before the transaction is sent. The signing key is read from
  `UNIV4_LP_PRIVATE_KEY` in the environment and never from a command line.
  `python3 scripts/selftest.py` runs 429 offline assertions pinned to golden
  vectors harvested from the reference implementation.

- Skill manifests may declare `metadata.agentos.category`, a subject-matter tag
  distinct from `capabilities` (which describes risk surface, not topic). The
  Skills page uses it to split shipped skills into their own headings, so a new
  crypto skill only has to edit its own frontmatter.

### Changed

- `edit_file` no longer fails on text that differs from the file only in
  formatting. It still tries an exact match first, then falls back through a
  chain of increasingly permissive strategies — indentation, whitespace runs,
  unescaped `\n` literals, smart quotes, and finally block similarity — and
  names the strategy that matched in its result. Text that appears more than
  once is still rejected rather than guessed, now with the line numbers of
  every match, and a failed edit reports the closest regions it found.

- The progress watchdog now sees repeated *successful* calls, not only repeated
  failures. An agent reading the same file over and over produced a clean result
  every time, so by every measure the turn was making progress while burning
  iterations and context on nothing. A call is counted as a repeat only when its
  result is byte-identical to the previous one for the same tool and arguments —
  re-reading a file that changed is real work, and its differing result resets
  the count.

- The Skills page renames two group headings and adds one: `Partners` →
  **Partner Skills**, `Shipped with AgentOS` → **AgentOS Normal Skills**, and a
  new **AgentOS Crypto Skills** between them for bundled skills declaring
  `category: crypto`. Partner skills still win over every other grouping, and a
  local or hub-installed skill cannot move itself under an AgentOS-branded
  heading by declaring the category.

### Fixed

- `senior-unilp-manager`'s confirm gate could be passed with calldata the
  reviewer never saw. The gate spans two processes — a dry run prints a
  `PLAN_HASH`, a human approves it, a second invocation broadcasts with
  `--confirm` — so any flag that reaches the calldata without reaching the hash
  could be swapped in between. Four did: `increase --recipient` fed the sweep
  action while being neither hashed nor displayed, `approve --expiration-days`
  set the Permit2 expiration outside a hash that covered only token and amount,
  `mint --max-tick-drift` could be widened at broadcast to disable the
  re-validation it was approved with, and the deadline *offset* was free to
  change. Every calldata-affecting flag is now bound into the hash. The
  absolute deadline stays out on purpose, so a re-run minutes later still
  matches. New tests mutate one flag at a time across all six subcommands and
  require a different hash, and hold each command to a frozen field set.

- A cron `update` that changed `enabled` alongside other fields discarded the
  rest of the patch. The enabled branch returned right after pause/resume, and
  the Web UI's save always carries `enabled` — so saving a paused job dropped
  its name, text, schedule, timezone and delivery with no error. The transition
  now applies and processing continues, and `enabled` enters the patch so
  `job.enabled` tracks the status, which is what Resume on an auto-disabled job
  needs to take effect.

- The "Set &lt;VAR&gt;" dialog on the Skills page rendered its value field with a
  class that was never defined, so the input fell back to user-agent styling and
  was indistinguishable from the dark panel behind it — the field looked absent.

- Six fixes to the `/control/skills` surface. A wallet-published skill reaches
  the Bankr source only by being named in a wheel-shipped allowlist reviewed in
  this repo, which is the same review path a catalog entry gets, so it now
  groups with Bankr and shows the brand mark on the Installed tab; the provider
  is hardcoded rather than read from the payload, so a hostile registry row
  cannot mint a brand for itself, and the author handle rides along as credit
  and stays searchable. The Bankr and Capminal panels name the prerequisite
  skill each catalog needs, and Capminal infers its category from tags instead
  of hardcoding `crypto`. On status: "No requirements" is gone, since a skill
  with no declared dependencies runs exactly like one whose dependencies are
  satisfied — both are Ready, with the nuance in the tooltip — and Disabled gets
  its own grey bucket instead of showing as "Needs setup" and sending operators
  hunting a dependency that was never missing. A payload without an explicit
  status no longer vanishes from every filter, and a blank or whitespace-only
  env var counts as missing rather than reporting Ready until it fails at
  runtime.

- The packaging test that checks skill docs for links the wheel strips built its
  paths with `str()`, which emits backslashes on Windows, while both things it
  compares against spell those paths with forward slashes. Nothing matched on
  `windows-latest`: force-included files were never skipped and every known
  stranded reference read as newly stranded. Paths are compared as posix now.

- `senior-unilp-manager` sent an agent round in circles on "add N of my token as LP
  from the current price up to a market cap of X" — one real run spent twelve minutes
  and forty commands without reaching a mint. Several things compounded, all fixed
  here. **§8 documented the single-sided rule backwards** (it claimed a range above the
  current price takes `currency1`; it takes `currency0`), so the agent picked the wrong
  side, was refused, assumed it had the wrong pool, and went looking for another one.
  **A hook was treated as disqualifying**: the docs only noted that Clanker/Liquid
  reject third-party LPs, so the Doppler pool — the only one with real depth — was
  abandoned for dust pools at 85% fee tiers; §8 now gives the per-hook policy and says
  to read the decoded `BEFORE_ADD_LIQUIDITY` flag. **`ticks` snapped outward
  unconditionally**, so a band starting at today's price always straddled the current
  tick and came back two-sided; `--from-current` now pulls the near edge onto one side,
  keeping the larger part of the band. `--mcap-lower` / `--mcap-upper` may be given in
  either order rather than erroring, since which is larger depends on where the target
  sits. `pools` ends with a `recommended pool` block — deepest by TVL, id in full,
  whether `--allow-hooked` is needed, and the next command. Part B opens with a
  five-command recipe covering the `approve` step, which the agent kept skipping.

- `senior-unilp-manager` lost USD prices to rate limiting far too easily, and `ticks`
  turned that into a hard failure. GeckoTerminal's free endpoint refuses after a couple
  of calls in quick succession, and since every command is a fresh process the
  in-memory cache never helped — running `pools` and then `ticks` on what it found was
  enough to trip it. Prices are now cached to a short-lived file shared across
  processes, and a throttled lookup says it is temporary and worth retrying instead of
  reporting "no USD price", which read as a property of the token and sent callers off
  to look at other pools.

- A turn could die with `TypeError: 'NoneType' object is not iterable` partway
  through a streaming reply, taking the whole answer with it. The OpenAI-compat
  stream reader read `choices`, `delta`, `tool_calls` and each tool call's
  `function` with a `dict.get(key, default)` — but that default only applies
  when the key is *absent*, and several gateways send the key with an explicit
  `null` instead of omitting it (a text-only delta carrying `"tool_calls":
  null`, or a usage-only final chunk carrying `"choices": null`). Those reads
  now treat null and missing identically, so a chunk shaped that way is skipped
  rather than crashing the turn. The non-streaming path read `choices` the same
  way and is fixed alongside it.

- Tool schemas from MCP servers went to the provider exactly as the server
  emitted them, so one malformed tool could fail the whole request and take
  every other tool down with it. Schemas are now normalized once at discovery:
  `$ref` into `$defs` is inlined, `anyOf`/`oneOf` unions that exist only to
  permit `null` collapse to their concrete branch, `"type": ["string", "null"]`
  becomes `"string"`, objects without `properties` gain an empty one, and
  values that are not schemas at all are dropped along with any `required`
  entry naming them.

- Side-task LLM calls spent tokens that nothing recorded. Analysing a document
  and describing an image each built their own provider client, so the cost
  appeared on the provider bill but never in `agentos cost`. Those calls now run
  through one auxiliary client that bills the session that triggered them and
  additionally records them under an `aux:<task>` scope, keeping runtime cost
  separable from turn cost. Two copies of the provider-to-credential mapping in
  `tools/builtin/media.py` collapse into one — the document path had only ever
  read the environment, so it ignored a key configured in `[llm]` for the same
  provider and now finds it.

- A side task with no reachable API key sent the request anyway and failed on
  `Illegal header value b'Bearer '`, which named neither the provider nor the
  variable to set. It now fails before the request with both. Local backends
  such as Ollama, which authenticate by reachability rather than by key, are
  unaffected.

- A failing provider request read its error body whole. That body is written by
  whatever sits in front of the provider — a WAF's HTML block page, a proxy's
  stack trace — and has no size contract, so the read was unbounded; on the
  Anthropic path the entire decoded body then became the `ErrorEvent` message
  and flowed into the agent's context. Error bodies are now read to a bound and
  summarised: JSON keeps its `error.message`, an HTML page collapses to its
  title and size, and anything else is truncated with the cut made visible.

- `skill_view` now resolves `{baseDir}` to the skill's install directory and
  opens every read with a `[Skill directory: ...]` line. The placeholder is how
  every bundled skill names its own scripts, but nothing had ever expanded it and
  nothing else in a session revealed where a skill lived — so an agent handed
  `python3 {baseDir}/scripts/lp_read.py` looked for that path under the
  workspace, found nothing, and reported the skill as not installed. Expansion
  happens at render time, not at load: `skill_edit` writes `SkillSpec.content`
  back to disk, and expanding earlier would bake one machine's absolute path
  into a shipped `SKILL.md`.

- The Skill dialog rendered `[object Object]` for every declared environment
  variable. `_requirements_item` put `SkillRequires.env` on the wire, which is a
  list of `SkillEnvVar` dataclasses, instead of `env_names`. No bundled skill had
  declared `requires.env` before now, so nothing had hit it.

## [2026.7.31] - 2026-07-31

### Changed

- Onboarding router tier defaults move up a generation across all three
  gateway profiles (`openrouter`, `bankr`, `opencap`): C1 goes from
  `minimax-m3` to `gpt-5.6-luna` and C3 from `claude-opus-4.8` to
  `claude-opus-5`. On the OpenRouter profile C0 moves to
  `deepseek/deepseek-v4-flash` so C0 and C1 do not collapse onto the same
  model and the cheap tier keeps its purpose. `claude-opus-5` is registered
  in the model catalog and pricing tables, so its context window is 1M rather
  than the 200K default and the usage tracker reports real cost.
  `minimax-m3` stays as the `image_model` vision route and is deliberately
  left out of the migration maps, which apply to every tier including
  `image_model` (#169).

- The Pilot Router docs now describe the C0–C3 tiers — what each tier is for,
  which model each gateway profile assigns to it, and how to pick one — and
  the OpenCAP routing page no longer mentions `oc-uncensored-1.0` (#170).

### Fixed

- Any skill that called an authenticated HTTP API was dead on arrival. The
  outbound guard matched credential-ish *names*, so `http_request` refused
  every `Authorization` and `x-api-key` header, and `exec_command` refused
  `{"sellToken": …}` (a web3 asset, not a token), `grep "token: "`, and
  `CAP_API_KEY=$(jq -r …)` — while a real key pasted inline passed through.
  With no working call path and no approval route, the model routed around it
  by writing the key to a file and running that, which the guard never
  inspected (#165).

  The guard now matches credential **values** — a PEM block, a
  vendor-prefixed provider key, a DSN password, an `/etc/passwd` line — and
  leaves names alone. An opaque API key in a header is how authenticated APIs
  work and is no longer refused. The shell check runs only on commands that
  can reach the network, mirroring the gate `execute_code` already applied.
  Blocks now name a working alternative instead of dead-ending, and
  `AGENTOS_SENSITIVE_PAYLOAD_DISABLED=1` turns the check off.

  What replaces the pattern match is a credential path: a skill declares
  `metadata.requires.env`, and those names — and only those — are forwarded
  into `execute_code`'s sandbox for the session that loaded the skill, so the
  value never enters the transcript. A skill AgentOS did not ship cannot
  declare one of AgentOS's own provider keys.

### Added

- Command output is scanned for credentials before it reaches the model.
  `exec_command`, `background_process` and `process(action=log)` mask
  vendor-shaped keys, auth headers, JWTs, private keys and DSN passwords.
  File content gets a non-reusable sentinel rather than a head/tail mask, so
  an agent that reads a key and writes it back cannot silently corrupt it.
  `AGENTOS_REDACT_SECRETS=0` disables it; the value is read once at startup so
  a command cannot switch it off mid-session.

- `AGENTOS_STRIP_PROVIDER_ENV=1` withholds AgentOS's provider credentials from
  child processes. Off by default because bundled skills read those names from
  `os.environ`.

### Security

- `AGENTOS_GATEWAY_TOKEN` and the sandbox guard switches no longer reach
  child processes. Every `exec_command` previously inherited `os.environ`
  verbatim, including the token that authenticates to the control plane.

- `http_request` now refuses cloud metadata endpoints (`169.254.169.254`,
  `metadata.google.internal`, ECS task credentials). The repo already shipped
  an SSRF guard and `web_fetch` used it, but `http_request` validated only the
  URL scheme. Ordinary private addresses stay reachable — unlike `web_fetch`,
  this is the tool people point at a local dev server on purpose.

## [2026.7.30] - 2026-07-30

### Added

- Native support for Capminal Skills (`Capminal/agent-skills`) in the Skills
  hub: browse, inspect, and install allowlisted Capminal skills with publisher
  branding, carried by a Capminal brand mark that falls back cleanly when the
  logo cannot be fetched (#144).

### Changed

- Runtime dependencies in `pyproject.toml` now carry upper bounds, so a major
  release of a dependency cannot land in an install that was resolved against
  the previous one (#153).

### Fixed

- The agent could not tell which of its installed skills applied to a request,
  and answered from general knowledge instead. Four separate causes, each of
  which alone was enough to produce that:

  - The prompt budget was a cliff. One skill over it and *every* description in
    the block was dropped for a name-only list — a 27k render fell to 3.5k
    against a 24k budget, so 20k of the configured allowance bought nothing and
    the model had never seen a single description. Descriptions are now
    shortened to the longest length that fits (the widest, not the first that
    works: 451 chars where a fixed step would have settled for 320), and skills
    are only dropped once even a names-only list overruns. A default install
    was unaffected; the cliff was reached by installing skills, which is
    backwards.
  - Names-only mode told the model to call `skill_view` on every entry that
    might be relevant — up to one call per skill, which no model will do — and
    never mentioned `skill_list`, which returns every description in one call.
    It now points at `skill_list`, and only when the session actually has it.
  - With prompt caching on (the default), the block was delivered as a *user*
    message headed "not a user request … use it only when it is relevant",
    contradicting its own "read this before answering" from the weakest
    position in the request. When the skill list is the same every turn
    (relevance filtering off, the default) it now belongs to the cacheable
    system prompt instead, which is also where it is cheapest.
  - Scheduled (cron) turns received the block but not `skill_view` or
    `skill_list`, so following it was impossible. Both tools — read-only — are
    now on the cron allowlist.

- Asking for a skill that is not installed read as a broken tool. `skill_view`
  answered with what *not* to do and "tell the user the skill is not installed",
  offering no next step even when a configured hub carries the skill and the
  tools to fetch it are in the session — so a model dressed the dead end up as a
  failure, reporting that `skill_view` "returned error: 14", a code that exists
  nowhere in AgentOS. It now says the lookup worked and the skill simply is not
  here, names installed skills with similar names, and points at
  `skill_search_community` — only when the session can actually reach it, and
  always as an offer to install rather than an instruction to (#162).

- Reading a large skill cost the whole skill. `skill_view` returned every byte
  of a SKILL.md, and unlike the system prompt a tool result is not cached, so a
  56 000-character hub skill spent ~14 000 tokens per read and again on every
  re-read — the shape behind reports of skill loading being slow and expensive.
  Over `[skills].max_skill_view_chars` (new, default 10 000) it now returns the
  skill's opening sections plus an index of the rest, read on with
  `skill_view(name, section="<title>")`. Across the skills on a real install
  that is 43% fewer characters, and 80–87% on the largest. Shipped skills are
  unaffected: the largest is 21 600 characters and the median 2 400. A body with
  no headings, or one only slightly over the ceiling where the index would cost
  more than it saves, is still returned whole.

- A skills block that quietly lost its descriptions was indistinguishable from
  an operator uninstalling skills: nothing was reported as dropped and the
  character count simply fell. Each turn now records `skills_render_mode` and
  `skills_description_max_chars` in the decision log, and any render below
  `full` is logged as `skills_filter.budget_degraded` with what to change.

- A skill's linked files were named with the platform separator, so on Windows
  the index offered `references\api.md`. A model quotes that back as
  `file_path`, where the backslash is a JSON escape, and it matches neither the
  tool call nor how a `SKILL.md` writes its own links. Paths are emitted as
  POSIX now. Nothing was unreadable — the reader already normalised separators;
  the defect was in what the agent was told to type.

- Skill cards in the Web UI overflowed their grid tracks and changed height
  with their content, so the hub grid reflowed as cards loaded. The card layout
  is fixed now and long text is contained rather than pushing the track wider
  (#135, #161).

- The **Installed** chip in the skill detail dialog did not reflect whether the
  skill was actually installed (#121).

## [2026.7.29] - 2026-07-29

### Added

- Bankr skills published from bankr.bot — the ones that live under an author's
  wallet address instead of in the `BankrBot/skills` repository — can now be
  browsed and installed like any other hub skill, starting with
  `stock-premium-lp-manager`. They arrive as JSON with the body inline, so the
  `SKILL.md` is synthesized from the payload rather than downloaded from a
  repository, and the skill is credited to its author rather than inheriting
  Bankr's brand. As with the repository half, only allowlisted skills can be
  installed through the Bankr source, so it cannot be used to pull an arbitrary
  author's skill and record it as having come from Bankr's hub.

### Security

- `SECURITY.md` now answers what happens to an audit report: findings go
  through the private advisory form rather than a pull request adding an audit
  document to the repository, there is no bug bounty program, and a researcher
  whose report leads to a fix is credited in that fix's release notes (#154).

## [2026.7.28] - 2026-07-28

### Added

- A new chat can be started from anywhere in the console with
  `Cmd/Ctrl+Shift+O`, using the same flow as the New Chat button. The button
  tooltip shows the platform-appropriate hint (#131, closes #120).

### Fixed

- The settings screen called itself three different things depending on where
  you looked. The route title, sidebar item, page heading, browser tab title,
  and the docs now all say **Agent Setup** (#125, closes #123).

## [2026.7.27] - 2026-07-27

### Added

- A variable reported as missing is now checked against the places a
  credential may already live. If `gh auth login` has been run, `GITHUB_TOKEN`
  is reported as available from the GitHub CLI and can be imported with
  `agentos env import GITHUB_TOKEN` or a button on the Environment screen.
  Checking runs `gh auth status`, never `gh auth token`, so nothing reads a
  secret to decide whether one exists; importing only happens when asked for.
- When a skill's requirements are unmet, `skill_view` appends a setup note
  saying what is missing and what to do about it — and what to do depends on
  who is listening. A chat channel is told a secret must not be collected
  there because it would be stored in the conversation; an unattended run is
  told to continue and state what does not work; an interactive session gets
  the actual command. The skill still loads either way.
- Environment variables can be managed from AgentOS instead of by hand-editing
  `~/.agentos/.env` and restarting. Every surface that could already *detect* a
  missing variable can now *fix* it: a new **Environment** screen in the Web UI
  (`/env`), an `agentos env list|get|set|unset` command, `env.*` gateway RPC,
  and a **Set &lt;VAR&gt;** action in the Skills dialog next to the existing
  install action. Setting a variable applies it to the running gateway, so a
  skill that was ineligible for want of one becomes eligible without a restart.
- Skill manifests can describe the variables they need — a description, where
  to obtain the value, and whether it is a secret — instead of only naming
  them. Existing manifests using the plain `requires.env: [NAME]` list keep
  working unchanged.
- Skills can also declare non-secret settings under `metadata.agentos.config`,
  stored in the TOML config under `[skills.config]` rather than in `.env`.
  Their current values are appended to what `skill_view` returns, so the agent
  starts from what is configured instead of asking.
- The agent has `env_list` (names and set/unset state, never values) and, gated
  behind the approval queue and hidden by default, `env_set`. There is no
  reveal tool: a model that can read back stored credentials is one prompt
  injection away from exfiltrating them.
- "Is the agent actually being offered this skill?" is now a question with an
  answer. Every skill row from the gateway, and every line the agent's own
  skill listing prints, carries whether the skill is offered and — when it is
  not — which of six reasons applies: model invocation is disabled in its
  manifest, a requirement is missing, a tool it needs is not enabled in this
  session, a native tool supersedes it as a fallback, relevance filtering
  skipped it for this message, or the injected skills block was full. The
  explanation is one sentence naming what to do, and it never contains a
  filesystem path. Ready and offered were previously the same green dot, which
  is why a perfectly installed skill could sit there being silently withheld.
  Five of the six answer from the installed set alone, so the Skills page shows
  them before you send anything; only the relevance-filtering one needs a
  message to rank against and stays in the decision log.
- With `[tools] enabled = false`, skills that require a tool are now reported as
  withheld rather than available. The Skills page previously answered against
  everything the install could offer while chat answered against a turn with no
  tools at all — the same skill, two answers.
- How a skill was acquired — `shipped` with AgentOS, installed from a `hub`, or
  a `local` directory you added — is now a fact AgentOS records and reports,
  alongside the source, identifier, version, and install time for hub installs.
  It is derived from the install record rather than guessed from which
  directory the files sit in, so moving a skill does not change the story of
  where it came from.
- The same record answers whether Update and Remove will actually work. A
  hub-installed skill whose files no longer sit where the lockfile recorded
  them keeps Update — an update re-fetches by identifier — and loses Remove,
  because AgentOS will not delete files it cannot prove it owns. The Web UI
  says so instead of offering a button that fails.
- Skills can name a publisher, so a partner's skills carry that partner's
  identity whether they shipped with AgentOS or you installed them from that
  partner's hub. Publishers are allowlisted **inside AgentOS**: a `SKILL.md` or
  a hub catalog can only *select* a recognized publisher by id, never describe
  one. A third-party skill that writes a partner's name, URL, and logo into its
  own frontmatter renders as an ordinary unbranded skill. Selecting an id is
  restricted too: only a skill shipping inside the release may name its own
  publisher, and an installed one is branded by the hub catalog row it came
  from, so a directory dropped into a skills path can never appear as a
  partner. Publisher is independent of provenance — one says whose name is on a
  skill, the other where the text came from and under what licence.
- `agentos skills list --json` gained `publisher` and `acquisition`, built by
  the same code the gateway and the Web UI use. It deliberately has no
  `availability` key: that depends on a chat session's tool surface, which a
  CLI process does not have, and an absent key means "not computed" rather than
  "not offered".

### Changed

- The Skills screen's Installed tab now groups cards by where a skill came
  from — **Partners**, **Shipped with AgentOS**, **Installed from a hub**,
  **Your local skills** — instead of by which directory holds the files. The
  storage layer is still shown, as a chip on each card, because it decides
  which skill wins a name collision; it no longer decides the heading. If you
  navigated by the old `Bundled` / `Managed` headings, the cards under them are
  now under `Shipped with AgentOS` and `Installed from a hub`.
- `skills.max_skills_prompt_chars` now defaults to **24000**, up from 8000. The
  bundled skill set renders to about 16k characters with descriptions, so the
  old default silently forced every default install past the budget and into
  name-only mode — the model had never seen a skill description on a stock
  install. Raise it further if you install many skills; lower it if you run a
  model with a small context window, where the whole-request ceiling can be
  smaller than this budget. See
  [configuration.md](docs/configuration.md#skill-prompt-budget).

### Security

- Environment writes are refused for names that steer subprocess execution
  (`PATH`, `LD_PRELOAD`, `PYTHONPATH`, `EDITOR`, …) or AgentOS runtime posture
  (`AGENTOS_AGENT_PERMISSIONS`, `AGENTOS_GATEWAY_TOKEN`, `AGENTOS_STATE_DIR`,
  …). Every tool AgentOS spawns inherits `os.environ` and several guards are
  read from it, so a writable surface without this gate could widen what the
  agent is allowed to do. The gate applies on write only — values set in your
  shell or by editing the file directly keep working, and the `AGENTOS_` prefix
  is not blanket-blocked.
- Listings never carry a value. `env.reveal` is a separate method, rate limited
  to five per thirty seconds and written to the audit log.
- The Hermes migration wrote the migrated `.env` at the default umask, leaving
  imported credentials world-readable on a typical box. It now writes `0600`,
  like every other `.env` AgentOS creates.

### Upgrade notes

- Two `.env` lines that AgentOS previously ignored now take effect: a
  bash-style `export KEY=value`, and the first entry in a file saved with a
  byte-order mark. Both were parsed into unusable keys before (literally
  `export KEY`, and `\ufeffKEY`), so the variable was not set. If your `.env`
  has either, expect that variable to start being applied — which is what the
  line was written to do. Values exported in your shell still win over the
  file, so nothing that was already working changes.
- CLI logs now go to stderr instead of stdout. Anything capturing a command's
  stdout to collect log output needs `2>` instead; in exchange, `--json`
  output is parseable on an install that has a populated `.env`.
- The skill snapshot cache is invalidated once on first run, so the first
  command after upgrading rescans skills from disk.

### Removed

- The session-flush subsystem is gone. It wrote a "flush receipt" before
  destructive compaction and never earned its keep: roughly 8,000 lines for a
  memory path that underperformed. Compaction still records a durable
  checkpoint first, so the pre-image it recovers from is unchanged.
- The `memory.flush_*` and `memory.repair_*` configuration keys are no longer
  read. An existing `agentos.toml` keeps working — the keys are dropped on load
  with one warning naming them, and the file is rewritten on the next config
  save. They will be rejected outright in 0.2.0.

  Removing `memory.flush_enabled`, `memory.flush_compaction_safety_mode`, and
  `memory.flush_compaction_requires_safe_receipt` matters most. With no flush
  service left, no receipt can ever be written, so `flush_enabled = true`
  combined with `block` (or the legacy `requires_safe_receipt`) would have made
  compaction demand a receipt nothing could produce: refused on every turn,
  context window filling until the provider errors, with a single warning line
  as the only clue.
- `sessions.reset` and `sessions.contextCompact` no longer return a
  `flush_receipt` field, and `agentos reset` no longer prints a "Flush mode"
  line. Both described work that no longer happens.

### Fixed

- `env_key` is not always a variable name: providers that authenticate by
  OAuth carry the literal string `"OAuth"`, which put a variable called
  `OAuth` on the Environment screen that nobody could set.
- `skill_list` no longer tells the model to call `env_set`, which is hidden by
  default and so usually not callable — the same dead-end this feature exists
  to remove.
- A `.env` value with significant leading or trailing whitespace was written
  unquoted and then silently trimmed when read back. The OpenClaw migration
  carries a command allowlist across, and its entries are prefix patterns:
  `"^pytest "` with the trailing space matches that command, while `"^pytest"`
  without it matches anything starting with those six characters. Migrating an
  allowlist and quietly widening it is the wrong direction.
- `.env` parsing now recognises the bash-compatible `export KEY=value` form.
  A hand-written `export GITHUB_TOKEN=…` was previously invisible to AgentOS,
  and a save would have appended a second, competing definition.
- `/reset` in the standalone chat TUI works again on sessions with a non-empty
  transcript. It had been gated on a flush service that is never constructed,
  so it aborted every time; `/compact` printed a matching false warning.
- The skills block no longer writes an absolute filesystem path for every
  skill into the system prompt. Nothing read it — skills are looked up by name,
  and the skill-reading tool explicitly tells the model not to go looking on
  disk — while it accounted for roughly two thirds of the block and put the
  user's home directory in front of the model on every turn. Removing it, with
  the raised budget above, is what lets a stock install list every skill with
  its description.
- Upgrading lifts an existing `skills.max_skills_prompt_chars = 8000` to the new
  default. The key is materialised into every saved `config.toml`, so raising the
  default alone would have reached new installs only, and 8000 is exactly the
  value that cannot fit the shipped skills' descriptions. The rewrite runs with
  the config migrations on the next gateway start, takes the usual timestamped
  backup, and touches only that exact old default — a budget someone chose is
  left alone.
- A skill that appears in a skills directory while the gateway is running is
  now picked up on the next turn instead of at the next restart. The cache was
  only cleared through AgentOS's own install paths, but the directories are
  shared: `agentos skills install` runs in a separate process, and
  `~/.agents/skills` is written to by other agents on the same machine. A skill
  from either was on disk, absent from `skills.list`, absent from the prompt,
  and unmentioned in any log. The cache is now validated against the same
  file manifest the on-disk snapshot already used, which costs one stat sweep —
  measured at 0.6 ms for 65 skills — on each load.
- `~/.agents/skills` and `<project>/.agents/skills` are honoured when they are
  created after startup. Both resolved once at boot and a missing one collapsed
  to "no such layer", so the first cross-agent install on a machine stayed
  invisible until a restart. The managed directory was already exempt for this
  exact reason; these two now match it.
- The guidance above the skills list no longer argues against using it. It
  opened with "Skills are optional task playbooks" and told the model to load
  one "only when a listed entry clearly matches" — while the same block, in the
  compact mode a stock install always fell into, listed nothing but names. A
  bare name matches nothing clearly, so the instruction could not be followed
  and the honest reading was "skip it". The two failure modes are not
  symmetric: loading a skill that turned out to be unnecessary costs a little
  context, and skipping one that carried the right endpoints, commands, or
  conventions produces a confidently wrong answer. The block now says so, asks
  the model to load on partial relevance, and — when only names are listed —
  states plainly that a name is not enough to rule a skill out.
- When the skills block does overflow its budget, the skills it drops are no
  longer chosen by load order, which always landed the cut on the skills an
  operator had installed. The cut now follows layer precedence, so `extra` and
  then `bundled` skills go before the ones in a writable skills path. The drop is
  also reported instead of being silent: a `skills_filter.budget_truncated`
  warning naming the dropped skills, and a `prompt_budget` reason on each
  affected skill.
- The skill count and skill-id list in turn metadata and the
  `skills_filter.applied` log counted skills that the budget had already thrown
  away, so the one place that could have revealed the problem asserted
  everything was fine.
- Setting an environment variable or installing a missing binary now takes
  effect for the agent without a gateway restart, which is what the
  Environment feature promised. The chat path built one eligibility cache at
  import time and remembered a *negative* lookup for the life of the process,
  while every other surface rebuilt its own per call — so the Skills screen
  reported a skill as ready while the agent refused to be given it, forever.
- Browsing or searching a skill hub now also shows skills you already installed
  from that source, including ones its catalog does not list. A skill installed
  from a GitHub URL used to vanish from the page it was installed on, because
  an empty browse never returned a row for it.
- The Installed marker in the community list no longer goes stale after a
  removal, and no longer fires on a catalog entry whose *name* happens to match
  an unrelated skill's install *identifier*. Names are matched against
  installed names and identifiers against installed identifiers.
- Installing a skill while a search is open no longer loses the row when the
  search is cleared, and the skill dialog no longer unmounts itself when the
  list underneath it changes.
- A failed hub search reports the failure instead of rendering as "no skills
  match your query", and results the hub matched on a tag are no longer
  discarded by a second client-side filter that could not see the tag.

## [2026.7.26] - 2026-07-26

### Added

- Curated memory now nudges itself. Every N user turns — default 10,
  configured at `[memory.nudge]`, `interval = 0` disables it — a short
  background review runs after the reply is already on the wire and saves
  anything durable it found in the conversation. Machine traffic (cron,
  heartbeat, subagent, recall), the review turn itself, and turns where the
  agent already wrote to memory are excluded and do not advance the counter.
- OpenCAP is supported as an LLM gateway provider.
- Telegram shows a typing indicator while a turn is running.
- `SECURITY.md` documents GitHub private vulnerability reporting as the
  intake path for suspected vulnerabilities.

### Changed

- **Breaking:** channel authorization is now two connection surfaces —
  Control and Channel — backed by explicit RPC audiences, replacing roles and
  scopes. Telegram pairing is durable, group admission is explicit, and
  grants are revalidated before turns and tools. Owner/admin elevation is
  gone from tools, cron, the CLI, and the Control UI; sandbox and approval
  policy are unchanged. Channel roles, scoped tokens, access modes, and
  unauthenticated public Control are removed — existing configs using them
  need to move to pairing surfaces.
- Cron job management is scoped to the active profile, so jobs from one
  profile are no longer listed or mutated from another.
- Daily notes that the injection budget would discard are no longer read at
  all, cutting per-turn memory I/O.

### Fixed

- `/new` and `/reset` are non-destructive when flush is unavailable: the
  session is no longer discarded on a path that cannot produce a receipt,
  and compaction only demands a flush receipt when flush can actually
  produce one.
- The `MEMORY.md` migration is non-destructive — an existing file is
  preserved rather than overwritten.
- Turn captures are written atomically, so an interrupted write can no
  longer leave a truncated capture behind.
- Curated memory writes are locked on Windows, the injection scan covers a
  wider set of paths, and the hermes durability guards in the curated store
  are restored.
- `USER.md` counts as a memory source for write notifications.
- Unreadable curated files are surfaced as errors instead of being silently
  skipped, which previously left the agent blind to memory it could not
  read.
- The degraded-source list no longer grows one entry per failed metric.
- Slack dispatches Socket Mode slash commands and classifies slash-command
  conversations correctly.
- Discord completes native interaction responses and tolerates command
  registration failures instead of failing adapter startup.
- Telegram handles native bot-command mentions, preserves forum command
  reply targets, renders markdown replies, allows admitted DM slash
  commands, and keeps pairing runtime state serializable.
- Admitted senders are granted read access across channels.

### Removed

- Dream consolidation, the orphaned `flush_status`, the memory repair
  service, and the `agentos memory flush-session` command are removed.

## [2026.7.25] - 2026-07-25

### Added

- Added one fail-closed Control UI build contract,
  `python scripts/build_control_ui.py build`, for local source installs, CI,
  Docker, wheel/sdist publication, and wheelhouse releases. It requires
  Node.js 22 or newer, performs a clean locked npm install, enforces bundle
  budgets, generates an exact third-party license ledger, and verifies the
   resulting React bundle before packaging.
- OpenRouter's `openai/gpt-5.6-luna` is now the default LLM model.

### Changed

- The production Control UI is now the React 19 + Vite application on every
  route. Release wheels, source distributions, Docker images, and wheelhouse
  archives carry the same prebuilt, verified bundle; a missing or invalid
  bundle returns an actionable `503` instead of silently serving a different
  interface.
- Repository source builds and the provided source-install scripts now require
  Node.js 22 or newer and npm so they can build the Control UI before
  installing the Python package. Published wheels remain ready to run without
  Node.js.
- The SPA shell and runtime bootstrap are uncached while fingerprinted Vite
  assets are served with immutable caching. A runtime-injected base element
  lets one artifact serve `/control` and safe non-root custom prefixes,
  including deep-link refreshes; root, `/api`, and `/ws` prefixes are rejected
  because they overlap gateway routes.
- Guided setup and advanced configuration now share one Agent Setup workspace
  at `/control/settings`; the existing `/control/setup` and `/control/config`
  URLs remain compatibility routes, while adapter onboarding and credential
  validation now live with channel status and access management.
- Configuration clients now read one redacted `config.snapshot` and submit
  optimistic `expectedRevision` writes through a shared persist-first
  transaction. The gateway reports cumulative restart reasons, preserves
  write-only secret semantics, and provides explicit recovery when runtime and
  on-disk state diverge.

### Security

- The packaged Control UI now uses a same-origin Content Security Policy
  without `unsafe-inline` scripts. Theme initialization runs from a packaged
  pre-paint script; HTTP requests stay same-origin while explicit `ws:` and
  `wss:` remote-gateway profiles remain supported.
- Configuration snapshots never return stored secret values, and stale Control
  UI drafts fail closed when the active configuration changes on disk instead
  of overwriting an operator's out-of-band edit.

### Removed

- Retired the DingTalk, Matrix, QQ Bot, and WeCom channel adapters across the
  runtime, CLI, Web UI, configuration schema, install metadata, and current
  documentation. Supported messaging adapters are now Slack, Telegram, and
  Discord.
- Removed the retired Jinja Control UI template and its hand-maintained
  JavaScript, CSS, fonts, images, and vendored browser libraries. There is no
  legacy frontend fallback at runtime or in release artifacts.

### Fixed

- Control UI settings preserve the active configuration state, Bankr icons
  render correctly, and resetting a session reliably clears its client state.
- The collapsed Control UI sidebar toggle has improved interaction and layout.
- CLI onboarding prompts wrap correctly instead of overflowing narrow terminals.

## [2026.7.23] - 2026-07-23

### Added

- Mouse drag selection and copy in the full-screen `agentos chat` transcript:
  left-drag highlights text in the transcript pane and mouse-up copies the
  plain text (ANSI stripped, CJK width-aware) to the system clipboard via a
  cross-platform dispatcher (pbcopy, wl-copy, xclip, xsel, clip, OSC 52
  fallback) (#76).
- Rendering for reasoning-model think blocks in the CLI, with hidden tags and
  boundary markers so partial think content streams cleanly.

### Changed

- The waiting indicator is now turn-lifetime: it persists across the pre-token,
  mid-stream, and tool-call phases to give a consistent "agent is working"
  signal. `StreamingRenderer` uses the waiting indicator instead of a Rich
  `Live` instance, which removes ghost panel artifacts in Windows PowerShell.
- Markdown streaming keeps block and inline styles intact while preserving the
  raw buffer for downstream consumers.

### Fixed

- Telegram no longer deletes its persistent native command menu on adapter
  shutdown. Bot command menus are server-side configuration and must survive
  gateway restarts and overlapping adapter lifecycles (#74, fixes #52).

## [2026.7.22.post1] - 2026-07-22

### Added

- Managed MCP server configuration in the Web UI, with stdio, SSE, and
  Streamable HTTP transports, OAuth authorization, dynamic tool discovery, a
  Robinhood Trading preset, and a bundled safety-focused Robinhood skill (#66).
- Mouse-wheel scrolling and Home/End and Ctrl+A/Ctrl+E line navigation in the
  full-screen `agentos chat` interface (#67).

### Changed

- Promoted the MCP SDK to a standard dependency so remote MCP integrations work
  without installing an optional extra (#71).
- Renamed the Web UI chat assistant label from `Cap` to `AGENTOS` (#73).

### Fixed

- `agentos chat` full-screen transcript now responds to the first mouse wheel
  tick instead of needing several scrolls before the pane moves: the wheel step
  is larger and the tick that releases follow mode is compensated so the
  wrapped-line cursor leaves the viewport immediately (#69).
- Unauthenticated OAuth MCP servers no longer connect during gateway startup;
  authenticated servers continue to reconnect automatically (#72).
- MCP cancellation cleanup now closes partial Streamable HTTP and discovery
  state so slow or unavailable remote servers cannot leave open AnyIO contexts
  or crash gateway startup (#71, #72).

## [2026.7.22] - 2026-07-22

### Added

- `tools.enabled = false` provides an explicit plain-text mode for Ollama and
  other models that do not reliably implement native tool calls.

### Fixed

- `agentos chat` input frame now supports multiline input instead of
  submitting on every `Enter` (#62).
- Ollama multi-turn tool conversations now preserve assistant tool calls,
  correlate tool results by name, normalize native arguments, and retain the
  provider's model and completion reason, preventing repeated searches caused
  by malformed replay history (#44).
- Channel slash commands now render their RPC results instead of returning a
  generic `/<command> completed` acknowledgement; `/help` and `/history` also
  request the correct catalog/history payloads.
- Telegram Bot API sends retry transient connection failures before reporting
  delivery failure.

## [2026.7.20] - 2026-07-20

### Added

- `agentos chat` UX pass (issue #46):
  - The assistant speaker label now defaults to `agentos` (was hard-coded
    `cap`); override with the `AGENTOS_ASSISTANT_LABEL` env var. The
    label is sourced from a single place and consumed by the streamed
    `◢` marker, the pre-token waiting row, and the queued-turn marker.
  - Session display name now surfaces in the bottom toolbar
    (`title · model · [tier:cN]`) and `/status`. `/new <title>` persists
    the title as `SessionNode.display_name` so it survives a later
    `/resume`. The standalone `/new` path no longer drops the title
    silently (pre-existing bug).
  - `/c0` … `/c3` and `/auto` are now registered on both CLI surfaces
    (`cli_gateway`, `cli_standalone`). Gateway mode reuses the existing
    `router.hold.set` / `router.hold.clear` RPCs; standalone mutates the
    in-process `RouterControlHoldStore` directly.
  - The active Pilot Router tier hold shows in the bottom toolbar and in
    `/status` (or `auto` when no hold is set).
  - `SessionNode.derived_title` property fills the pre-existing dead
    hook, falling back `display_name → label → short opaque session id`.
  - The startup panel now renders `Session: <title> (<key>)` when a
    friendly title is known (plumbed through `StartupData` and the
    gateway welcome notice).
  - The active input row is now framed by a top and bottom rule
    (Claude Code style) so the typing area reads as a distinct box
    between the transcript and the bottom toolbar. Consistent across the
    gateway and `--standalone` surfaces.
  - Full-screen chat surface is now the **default** for `agentos chat`: the
    conversation renders in a scrollable in-app pane above a permanently-pinned
    input frame, so the frame stays visible while the assistant streams (no
    flicker, no dropped partial lines). The branded welcome screen (connect
    line + banner + tool/skill panel) renders at the top of the pane on launch
    — previously it was wiped by the alternate screen buffer. `PgUp`/`PgDn`
    scroll history; new output re-pins to the tail. Non-TTY / piped
    invocations fall back to native scrollback; `AGENTOS_CHAT_FULLSCREEN=0`
    forces native scrollback and `=1` forces full-screen.

### Changed

- The bottom toolbar now leads with the session title (or short key
  fallback) instead of only the opaque key segment, and shows the model
  alias after it.

### Fixed

- The framed chat input no longer balloons to fill the screen on a fresh
  launch. The input buffer window is pinned to a single row
  (`Dimension.exact(1)`) and a greedy spacer heads the layout, so the
  compact frame + toolbar stay pinned to the bottom of the terminal
  instead of the bottom rule + toolbar being pushed far below the
  `◢ you` row.
- `test_assistant_label_env_override` no longer wipes the subprocess
  environment (`PATH=""`), which crashed Python startup on Windows CI
  (`import _overlapped` → `WinError 10106`); it now layers the override
  on a copy of `os.environ`.

## [2026.7.19.post1] - 2026-07-19

### Changed

- Renamed the router display name from "AgentOS Router" to "Pilot Router"
  across the CLI, gateway, and onboarding surfaces.
- Synced the router docs with the `pilot-v1` default and the 3-option
  strategy selector.

### Removed

- The legacy `v4_phase3` router engine and its ~52MB model bundle no longer
  ship (Phase C): the module, the bundled weights, and the `lightgbm` /
  `joblib` / `scikit-learn` dependencies are gone from the wheel and the
  `recommended` / `ml-router` extras. A config that still pins
  `strategy = "v4_phase3"` keeps migrating to `pilot-v1` on load, and the
  removed `v4_bundle_dir` / `v4_use_aux_head` keys are ignored.

## [2026.7.19] - 2026-07-19

### Added

- Bundled `agentos` self-operation skill so the agent can drive its own
  AgentOS CLI and gateway. (#37)

### Changed

- AgentOS Pilot (`pilot-v1`), the self-trained on-device English router, is now
  the default router strategy. (#26)
- Router strategy migration: persisted `v4_phase3` selections are force-migrated
  to `pilot-v1` at gateway boot, and `v4_phase3` is dropped from the
  human-facing onboarding and router selectors. (#36)
- Bankr skills browse source: limited to two curated skills to avoid GitHub rate
  limiting, filled the skill descriptions, and added a brand-glyph logo
  fallback, a 📺 emoji avatar fallback, and an "Update" button backed by the
  `skills.update` RPC. (#39, supersedes #35)

### Fixed

- Skills UI: the installed badge desynced between cards after an install and
  reverted to "not installed" after a page refresh — installed skills are now
  matched by both name and identifier. (#39)
- Skill browsing crashed on an explicit JSON `null` description returned from the
  GitHub/Clawhub search boundary; the description now defaults safely. (#39)
- Local single-provider setups keep self-consistent router tiers, and several
  local-provider degrade gaps were closed (vLLM handling, empty-model honesty,
  and log visibility). (#30)

## [2026.7.18.post1] - 2026-07-18

### Fixed

- Release-hygiene re-cut of 2026.7.18. The initial 2026.7.18 tag only bumped
  `pyproject.toml`, so the repo's release-consistency guards
  (`tests/test_release_consistency.py`, `tests/test_install_scripts.py`) failed
  and the install docs/scripts still pointed at the prior tag. This post-release
  propagates the version across `uv.lock`, both consistency tests, `RELEASES.md`,
  `CHANGELOG.md`, the README install examples, and `install.sh`/`install.ps1`.
  No runtime code changes — the distributed software is identical to 2026.7.18.

## [2026.7.18] - 2026-07-18

### Added

- Interactive authentication provisioning when the gateway binds to a public
  interface: instead of refusing to start, `gateway start` now provisions a
  token interactively so a public bind is authenticated by default. `host` and
  `port` are configurable only via CLI flags (not runtime RPC). (#25)
- Browser-threat hardening for the gateway (#24). A loopback bind is not a
  boundary against a page in the operator's browser, so four fail-closed
  guards were added: a startup guard that refuses `auth.mode="none"` on a
  non-loopback bind (opt out with `auth.allow_unauthenticated_public=true`),
  WebSocket-handshake Origin validation (CSWSH), a `Host`-header allowlist
  (DNS rebinding), and an HTTP cross-origin guard on `/api/*`. Runtime
  `config.apply`/`config.patch` of `host` or `auth.mode` now reports
  `restartRequired: true`, since a host change does not rebind the live
  socket.

### Changed

- **BREAKING (opt-in deployments only):** the gateway now refuses to start
  when `auth.mode="none"` is combined with a non-loopback bind
  (`0.0.0.0`, a LAN IP, ...). If you deliberately run an unauthenticated
  gateway behind a reverse proxy / VPN / firewall, set
  `auth.allow_unauthenticated_public = true` (or
  `AGENTOS_AUTH_ALLOW_UNAUTHENTICATED_PUBLIC=true`). Default loopback
  deployments are unaffected. (#24)
- **BREAKING (opt-in deployments only):** `auth.mode="trusted-proxy"` no
  longer satisfies the public-bind guard. It only string-matched the
  client-suppliable `X-Forwarded-For` header (spoofable) and has no
  end-to-end resolver, so it did not actually authenticate. Use
  `auth.mode="token"` on public binds until real peer-IP validation ships.
  (#24)
- Reaching a loopback gateway through a custom hostname (e.g. an
  `/etc/hosts` alias to `127.0.0.1`) or a reverse-proxied Control UI now
  requires adding that origin to `control_ui.allowed_origins`; otherwise the
  `Host`/Origin guards reject it. The rejection message names the config key.
  (#24)

## [2026.7.17.post1] - 2026-07-17

### Fixed

- The `session_status` tool no longer fails on every call in a running
  gateway. It called `SessionManager.get_current_session()`, a method that
  exists only on test fakes and never on the production `SessionManager`, so
  the attribute access raised `AttributeError` and surfaced as
  `ToolError: Session manager not available`. It now resolves the calling
  session from the tool context — the same source the surrounding session
  tools already prefer — and loads it via `SessionManager.get_session()`.

## [2026.7.17] - 2026-07-17

### Added

- Curated memory stores, embedding refresh, and a pluggable memory
  provider layer (mem0). (#17)
- Restored the missing v4_phase3 local ML router bundle so the default
  router runs on-device instead of pinning to a single class, and
  corrected its attribution to OpenSquilla upstream. (#19)

### Changed

- Redesigned the Web UI chat transcript. (#15)

### Fixed

- `agentos memory embedding-download` now follows Hugging Face's CDN
  redirects. Every `resolve/main/...` URL answers with a 302 to a signed
  Xet CDN URL, but `httpx` does not follow redirects by default, so the
  download aborted with an `HTTPStatusError` before writing any data and
  the command never worked against the live API. (#20)

## [2026.7.15.post1] - 2026-07-15

### Added

- Partner-catalog skills system with a Bankr skills hub, and a
  Robinhood RWA address lookup skill (`robinhood-rwa-addresses`).

## [2026.7.15] - 2026-07-15

### Changed

- Relicensed the repository from MIT to **Apache-2.0** and added a root
  `NOTICE` file. Core modules derived from
  [OpenSquilla](https://github.com/opensquilla/opensquilla) (Apache-2.0)
  are now credited in `THIRD_PARTY_NOTICES.md`; the README credits
  OpenSquilla (built on) plus OpenClaw and Hermes Agent (influences).
  Wheels now ship `LICENSE`, `NOTICE`, and `THIRD_PARTY_NOTICES.md` in
  their dist-info license files.

## [2026.7.14.post1] - 2026-07-14

### Changed

- The Python distribution is now published to PyPI as **`use-agent-os`**
  (`uv tool install "use-agent-os[recommended]"`). The import package
  (`import agentos`) and the `agentos` CLI are unchanged. PyPI's project-name
  similarity rules reject `agentos`/`agent-os` variants (the bare name is held
  by an unrelated, abandoned 2022 project), hence the org-matching name.
- Built wheels are named `use_agent_os-<version>-py3-none-any.whl` (PEP 427
  normalization). Install scripts, the wheelhouse builder, the release
  workflow, and the README now reference the new filename; the README's
  primary terminal install is the PyPI command instead of a pinned wheel URL.

## [2026.7.14] - 2026-07-14

### Changed

- Re-release aligning the current version tag to 2026.7.14.
- Adopted CalVer versioning (`YYYY.M.D`). Because PEP 440 normalizes the version
  segment in wheel filenames (leading zeros dropped), tags use the same
  non-padded form, e.g. `v2026.7.15`.
- Install docs outside the README (`README.product.md`, `docs/quickstart.md`,
  `docs/mcp-server.md`, `docs/operations.md`) now point to the canonical README
  Installation section instead of duplicating version-pinned wheel URLs.

## [0.0.1] - 2026-07-05

Initial release of AgentOS.

### Core

- `agentos` Python package with the `agentos` and `gateway` CLI entry points.
- Unified gateway: one local Starlette server (`127.0.0.1:18791`) drives a
  single `TurnRunner` engine shared by the Web UI, the CLI, and every chat
  channel (Slack, Telegram, Discord, DingTalk, WeCom, Matrix, QQ). Tool
  calls, retries, approvals, and logs behave the same on every surface.
- Durable sessions, chat history, and replay data persisted in SQLite, with a
  per-agent workspace folder and bounded-depth subagents.

### Pilot Router

- Pilot Router picks the cheapest capable model tier (c0–c3) for each turn.
  The default `recommended` install ships the router; `AGENTOS_INSTALL_PROFILE=core`
  or `--router disabled` turns it off and routes every turn to one model.
- Two selectable routing strategies. The default `v4_phase3` runs an on-device
  ML ensemble (BGE embeddings + LightGBM) that scores each turn locally with no
  LLM call; the `recommended` / `ml-router` extras install its runtime
  dependencies. Its ~75MB model bundle is kept out of git and is not
  distributed with the repo or the wheel in this release, so unless the bundle
  is restored locally the router degrades gracefully — it logs a warning at
  boot and pins every turn to the default tier. The alternative `llm_judge`
  strategy classifies each turn (R0–R3) via a small LLM call — a cloud model or
  a local OpenAI-compatible endpoint (Ollama / LM Studio / llama.cpp / vLLM)
  set with `judge_model` / `judge_base_url` — and needs no local model files.
- Onboarding (Web UI wizard and CLI) offers the strategy via the Mode dropdown —
  "Pilot Router (Local ML)", "Pilot Router (LLM Judge)", or "Disabled". The
  "Judge model" field applies to, and appears only for, the LLM Judge strategy.
- `/c0`–`/c3` slash commands (web chat and messaging channels) pin the router
  to a tier for the current session; `/auto` restores automatic routing. These
  share the same short-lived hold store as the LLM-facing `router_control`
  tool via the `router.hold.set` / `router.hold.clear` gateway RPCs.
- The router auto-select visualisation mounts in a dock directly below the
  chat input bar and shows the latest turn's routing state.

### Providers

- Talks to 20+ LLM providers behind one config. **OpenRouter** is the default
  (`llm.provider = "openrouter"`, base URL `https://openrouter.ai/api/v1`,
  env `OPENROUTER_API_KEY`). The **Bankr LLM Gateway**
  (`https://llm.bankr.bot/v1`, env `BANKR_API_KEY`) is a selectable
  OpenAI-compatible gateway with its own tier profile. OpenAI, Anthropic,
  Ollama, DeepSeek, Gemini, DashScope/Qwen, Moonshot AI, Zhipu, Baidu Qianfan,
  and Volcengine Ark are also onboarding-verified.
- Model catalogs are fetched live from the provider's public endpoint at boot
  (context window, max output, vision support), with a hardcoded static
  fallback retained for offline boots.
- The `/model` slash command lists available models (name, id, provider,
  context window) across the TUI, web chat, and channel surfaces, with an
  optional `/model <filter>` substring filter.

### Tools, skills, and memory

- MCP-native tools and 37 bundled skills (coding, GitHub, cron, pptx/docx/xlsx/pdf,
  summaries, tmux, weather, and more) that load only when a task needs them.
  AgentOS can consume other MCP servers and expose itself as one
  (`agentos mcp-server run`, `mcp` extra).
- Persistent local memory: a `MEMORY.md` file plus dated Markdown notes,
  searchable by keyword (SQLite FTS) or meaning (`sqlite-vec`). Semantic recall
  runs on-device via a bundled BGE ONNX embedding model
  (`src/agentos/memory/models/bge_onnx/`), or can defer to OpenAI / Ollama.
- Built-in web search (Brave or DuckDuckGo) with SSRF-safe page fetching,
  document generation (PPTX/DOCX/PDF), image generation, and text-to-speech.

### Security and operations

- Layered security sandbox with three levels (Standard, Strict, Locked):
  Bubblewrap on Linux, `sandbox-exec` (Seatbelt) on macOS. Repeated denials
  auto-pause the agent; blocked output and tool results are sanitized so they
  cannot steer the model.
- Operator controls: human approval for risky tool calls, per-turn and
  per-session token/cost accounting (`agentos cost`), and diagnostics from both
  the CLI and Web UI (`agentos doctor`, the Web UI Health page).
- A `SchedulerEngine` with a built-in cron reader runs jobs via `agentos cron`.
- Config is auto-discovered (`AGENTOS_GATEWAY_CONFIG_PATH` → `./agentos.toml`
  → `~/.agentos/config.toml` → built-in defaults); environment-variable secrets
  always win over file values.
- One-way import from OpenClaw (`~/.openclaw`) and Hermes Agent (`~/.hermes`)
  via `agentos migrate`, with dry-run reports before applying.

### Brand and contribution

- Brand identity: the AgentOS wordmark and molecule mark.
- Plain pull-request contribution flow targeting `main`; relicensed to MIT.
