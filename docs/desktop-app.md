# Desktop App (macOS)

AgentOS App is the native desktop app for macOS 13 or newer, on Apple silicon
and Intel. It installs the engine for you, starts and supervises the local
gateway, and gives you chat and the Trading Desk in one window. It talks to
the same gateway as the [Web UI](web-ui.md) and the [CLI](cli.md), so
sessions, approvals and scheduled jobs are shared between all
three.

## Install

1. Download the dmg for your Mac from the
   [latest release](https://github.com/use-agent-os/agent-os/releases/latest):
   `AgentOS-<version>-arm64.dmg` for Apple silicon, `AgentOS-<version>.dmg`
   for Intel. The app is signed with a Developer ID and notarized, so it
   opens without any Gatekeeper workaround.
2. Drag AgentOS into Applications and open it.
3. On first launch the app looks for an installed `agentos` CLI. If none is
   found (or it is older than the app), the setup screen offers **Install**:
   it installs the `use-agent-os` engine — the same package the terminal
   install uses — with no terminal, Python or `uv` needed. If a gateway is
   already running on the configured endpoint, the app connects to it
   instead; **Connect to an existing gateway instead** does the same for a
   gateway on another host (see [Using a gateway on another
   machine](#using-a-gateway-on-another-machine)).
4. Pick a provider. OpenCAP is listed first as **Recommended**; any provider
   in the catalog works. **Test key** checks the key against the provider
   before you save, and the last step tries it for real. **Skip for now**
   leaves a "Choose a provider" card on Home until one is configured.

The managed gateway's output goes to `~/Library/Logs/agentos-desktop/gateway.log`
(Settings › Advanced › App logs). Settings › Advanced also has **Reinstall
engine** and **Remove engine**; removing the engine keeps `~/.agentos`.

## Using a gateway on another machine

The app does not have to run the gateway itself. Settings › Gateway ›
Connection has a **Run mode**: **Managed** (the default) starts and
supervises `agentos gateway run` on this Mac; **External** only connects to
a gateway that is already running, on this machine or on another one — a
server, a VPS, a home box. For an external gateway set:

- **Protocol**: **HTTP** for a plain bind (loopback, an SSH tunnel, a LAN
  bind with a token) or **HTTPS** for a gateway behind TLS (a reverse proxy,
  Tailscale Serve, `[tls]` in its config). The WebSocket follows: `ws://`
  with HTTP, `wss://` with HTTPS.
- **Host** and **Port**: where the gateway answers, as the app will reach
  it. Behind a proxy on `https://agent.example.com` that is host
  `agent.example.com`, port `443`.
- **Auth token**: the gateway's `auth.token`. A gateway reached from another
  machine must enforce one (`auth.mode = "token"`); the app sends it as a
  bearer token on every request and on the WebSocket connect.

Then press **Save**. If the app was running a gateway of its own at that
moment, it stops it — the app no longer manages one — and connects to the
endpoint you entered; a gateway it had merely adopted (one started from a
terminal) is left running. A gateway on another host must also know the origin
the app will present, which is the gateway's own: declare it there with
`agentos config set gateway.public_origin https://agent.example.com --config
~/.agentos/config.toml` and restart it. The recipes, and the `agentos
doctor` checks to run before exposing anything, are in
[Remote access](remote-access.md). For a full walkthrough from the published
image, see [Run the gateway in a container](container-gateway.md).

In external mode the app only reports the gateway's state: the light in the
sidebar footer, the Process row in Settings › Gateway and the menu bar
item show whether it is reachable, and none of them starts, stops or
restarts it — the gateway belongs to whoever runs it. The one action left
is **Reconnect**, offered when the saved endpoint differs from the one the
app is connected to. Configuration changes that need a restart (providers,
channels, the router) still ask the gateway to restart itself in place, as
they do from the Web UI.

To go back, set **Run mode** to **Managed**. A host that is not on this Mac
(the external gateway's) is replaced with the local default, HTTP on
`127.0.0.1:18791`, since a managed gateway binds here; a local host and port
you chose before are kept. Switching back to **External** before saving
restores the endpoint you had. On **Save** the app starts its own gateway, or
adopts one already answering on that endpoint, and connects to it.

## Chat and Trade

The mode pill at the top of the window reads **Chat | Trade** (⌘⇧T switches).

- **Chat** is the conversation surface: streaming replies, tool activity,
  approvals, `ask_user` question cards and artifacts — the same
  transcript the Web UI shows, in the desktop's own styling.
- **Trade** opens the Trading Desk: wallets, swaps, holdings, orders,
  history and allowances. See [Trading](features/trading.md).

The pill enters Trade at your newest desk chat. Any chat with the trading
agent opens in Trade when you pick it in the sidebar; every other chat opens in Chat.

The strip next to the pill shows **AWAITING** while a decision is waiting
for you and **RUNNING** while a mission is in flight.

### Choosing an agent

Before the first message, the Agent menu under the composer lists available
agents and opens **Manage agents…** in Settings. The choice carries over to
the next new chat. The chat header shows who answers the current session.

Trading chats start from Trade. At the start of each turn, the gateway reads
the current primary wallet, wallet addresses and labels, supported chains and
limits. Adding or removing wallets takes effect on the next turn in the same chat.

### Voice input

The microphone button at the right of the composer turns speech into text. It
is switched on when the gateway has an AgentOS Connect API key: create one at
[connect.useagentos.dev/api-keys](https://connect.useagentos.dev/api-keys),
and add it as `AGENTOS_API_KEY` in **Settings > Environment**. The button
turns on the next time a chat opens. A key written to `~/.agentos/.env` by
hand is read when the gateway starts. Without the key the button stays greyed
out.

Click the microphone to start. The text field becomes a live waveform that
moves as you speak, with the time recorded so far. The check button, or
⌘Enter, stops and transcribes; the cross, or Escape, discards the take. The text is added after
whatever is already in the composer, so you can read it over before sending.
A take ends by itself after five minutes.

macOS asks for microphone access the first time. Recordings are sent through
your gateway to the AgentOS speech service and are paid from the key's
balance; the key itself never leaves the gateway. If the balance is too low,
the key was revoked, or Speech is switched off for that key in Connect, the
app says which.

### Run modes

The sliders button right of the paperclip in the composer opens **Run modes**
for the open session:

| Control | What it does |
| --- | --- |
| Permission mode | Default, Ask, Auto or Bypass permissions for this session, each with what it does written under it. Default follows `permissions.mode` and names it ("Default (Auto)"); picking Auto itself pins the session to Auto even if the setting changes later. |
| Pilot Router | Turns [model routing](features/agentos-router.md) on or off for this session. |
| Usage | The session's token usage so far. |

### Files and cards in the chat

A file the agent generates shows as a **file card**: a tile drawn by kind
(spreadsheet, document, PDF, presentation, archive, data, code, web page),
the file name, a subtitle such as "Spreadsheet · XLSX · 5 KB", and a
**Download** button. Images and audio play inline.

Trading commands run with `--json` publish cards the chat renders live:

- **DCA mandates** show a countdown to the next buy, spent-of-cap progress,
  average buy price vs now and a buys chart, with **Pause**, **Buy now**
  and **Stop** on the card. A new mandate's **Approve & start** sits in the
  approvals area above the composer, not on the card. See [DCA](dca.md).
- **Uniswap V4 liquidity** cards show a pool, its range distribution or a
  position. See [LP cards](lp-cards.md) and [LP writes](lp-write.md).

The trading desk's **Liquidity** tab lists every liquidity position the
desk's wallets hold on Uniswap (V2, V3, V4), Aero and Aerodrome, on Base and
Robinhood Chain: the pair, the range with the price marked on it, the market
caps (USD) that range spans, what is deposited, unclaimed fees and gauge rewards, and the value. Out-of-range
positions come first. The engine reads the chain only while the tab is open
and serves its cache in between. A Uniswap V4 row has **Collect** and
**Remove** buttons: each prepares an order that waits for your approval on the
Approvals tab, and nothing is signed before that. Positions on the other
protocols are listed only. See [the liquidity book](lp-book.md).

## Sidebar

The sidebar groups sessions by date by default.

- **Session names** come from the first message, whether the chat started
  here, in the Web UI or in a channel such as Telegram. A name you set is
  never overwritten. See [Session titles](configuration.md#session-titles).
- **Right-click a session** to rename, pin, mark as unread, export as
  Markdown, archive or delete it.
- **Pinned** sessions sit in their own section at the top of the sidebar,
  above the other conversations. Right-click a session and choose **Pin** (or **Unpin**), or
  ask the agent in chat ("pin this session"). Pins are stored on the gateway,
  so the Web UI shows the same ones. See
  [Pin a Session](sessions.md#pin-a-session).

### Subagents under their session

A session that spawned subagents is one row, not one row per subagent. It has
a chevron at its left edge and, while closed, the number of sessions under it,
with a light beside the number while any of them is queued or running.

| Closed: the count and the running light | Opened: six subagents and one of theirs | A search that matches a subagent |
| --- | --- | --- |
| ![Two sessions with a chevron; the first shows 7 and a light](assets/session-tree/desktop-session-tree-collapsed-dark.png) | ![The subagents under their session, each with an avatar, a label and a state icon](assets/session-tree/desktop-session-tree-expanded-dark.png) | ![The search "guide" showing two matching subagents under their parent, the word visible in both labels](assets/session-tree/desktop-session-tree-search-dark.png) |
| ![The same, light](assets/session-tree/desktop-session-tree-collapsed-light.png) | ![The same, light](assets/session-tree/desktop-session-tree-expanded-light.png) | ![The same, light](assets/session-tree/desktop-session-tree-search-light.png) |

The pictures in this section are Chromium renders of the app's interface on
Linux, not captures from a macOS build: the window's vibrancy, the system
font and native scrollbars are not in them.

- **Opened, the subagents are rows beneath it**, one step in, and a
  subagent's own subagents a step further, in the order they were spawned:
  the order the [Session tab](#session) lists them in, whatever the view menu
  sorts the sessions by. A subagent's row shows its avatar (the one the
  Session tab and the web console draw for it) in place of the state dot, the
  label the Session tab gives it (the session name, else the first line of
  its task) and, where a session shows its age, its state as a shape: a tick
  for done, a cross for failed, a barred circle for cancelled, a clock for
  queued, the running light. It has no age column, so the label has the
  room; the tooltip gives the whole label, the state in words and the age,
  and VoiceOver the label and the state. A row the gateway lists with
  neither a name nor a task keeps its title.
- **Closed until you open it, and remembered.** What you opened stays open
  across a relaunch. Opening a subagent's conversation from anywhere (the
  Session tab's row, a transcript card, a notification, the last chat on
  launch) opens the rows above it, highlights it and scrolls it into view.
  You can close them again, and they stay closed until you open another
  session under them: going from one subagent straight to its sibling opens
  the parent again, so the open conversation always has its row.

  ![A subagent of a subagent, open and highlighted in the sidebar](assets/session-tree/desktop-session-tree-active-dark.png)

- **Unread.** An unread subagent has the unread dot on the corner of its
  avatar and its label in bold. While its session is closed, the session's
  count is set in bold on the accent's tint (and reads "…, unread"), at
  whatever depth the unread subagent is.

  ![A closed session whose count is tinted, and an open one with an unread subagent](assets/session-tree/desktop-session-tree-unread-dark.png)

- **Search and the view menu's filters keep the tree.** A subagent that
  matches (its label is searched too) is shown under its session, which is
  kept to carry it and opened for as long as the search lasts; closing it by
  hand lasts for that search.
- **Archiving a session hides its subagents with it.** They are not rows and
  a search does not find them until **Archived** is switched on in the view
  menu, the open one included: its conversation stays on screen without a
  row in the list.
- **Counts are of the rows the sidebar has loaded** (the newest 200
  sessions) and of what a search or a filter leaves, so a session's count
  can be lower than the number of subagents its Session tab lists.
- **Keys.** With a row focused, Right Arrow opens it, and pressed again moves
  to its first subagent; Left Arrow closes an open row, or moves from a
  subagent to its session. Return opens the conversation, as on any row. The
  chevron is a button of its own ("Show subagents of …") that Tab reaches
  just before its row, and the rows beneath are a group named after the
  session.
- **Everything else works on a nested row as on any other**: the right-click
  menu, renaming (the field starts from the label the row shows; leaving it
  as it is renames nothing), ⌘- and ⇧-click
  (a range runs over the rows as drawn, open subagents included; closing a
  session deselects the subagents it hides). Deleting a session deletes that
  session only, as before: its subagents become rows of their own.
- **Where a family is listed** follows its top-level session. A pinned subagent
  appears under Pinned. A subagent whose parent is outside the loaded list
  appears as its own row.

  ![A pinned subagent under Pinned, with its avatar, label and state](assets/session-tree/desktop-session-tree-pinned-dark.png)

### Selecting several sessions

| Action | Effect |
| --- | --- |
| ⌘-click | Add or remove one row from the selection. |
| ⇧-click | Select the range from the last row clicked, in the order shown (chats under open sessions included). |
| ⌘A | Select every row shown. |
| Escape | Clear the selection. |

Right-click inside the selection for one menu that acts on all of it:
**Pin**, **Mark as unread**, **Archive** and **Delete N sessions…** (asked
once). Rows the gateway could not delete stay selected and a toast gives
the count. A plain click still opens a chat and clears the selection.

## Scheduled jobs and skills

**Scheduled jobs** (⌘⇧J) opens as a panel over the current view, so checking
a schedule never leaves the conversation. Jobs use the same `cron.*` model
as the Web UI and `agentos cron`, with a natural-language schedule builder.
See [Scheduling](scheduling.md). **Skills** (⌘⇧S) browses and installs
skills; see [Skills](features/skills.md).

## GitHub work

An agent can answer mentions in GitHub issues and pull requests: see
[GitHub work](github-work.md) for what it does and how to set it up. **GitHub**
in the sidebar (⌘⇧G) shows that work in the app. The row and the key are there
while the gateway has it, switched on or off; an older gateway has neither.

- **The source**: whether GitHub is being read. When it is not, the page gives
  the reason, what to do about it, the setting and the commands to copy.
- **Needs you**: the tickets that wait for you, with why and the next step. First, once
  for all of them, that requested changes wait for your setup, with why and what to do.
- **Tickets**: all others, working, answered and stopped, with a filter. Open one
  to see its comments, what was decided on each and why. Its links lead to the
  thread and the reply on GitHub, and to the session of the latest run.
- **Decisions**: every comment that was decided, the latest first.
- While GitHub work is off, the page shows the steps that set it up. It cannot
  save them.

Titles, names and comments are shown as plain text. A character that shows
nothing or turns the text around gets a visible mark, such as `U+202E`.

After a new connection the page reads everything again. While the app is not
connected it keeps what it read last and says so. When you change to another
address in Settings › Gateway, nothing of the last gateway stays. Behind an SSH
tunnel the address is the same for every machine, so there the page goes by the
repository and the agent's GitHub account: until the gateway has named them after a
new connection, what is shown counts as old and nothing can be stopped, and if one
of them differs, all of it is dropped. If no answer comes for ten seconds, the page
says so and offers **Try again**. Two gateways with the same repository and the same
account look like one, and so do two with the same repository when the first has
never read GitHub and so knows no account.

**Stop ticket** is in an opened ticket. It says what it does and asks first. If the
gateway has not answered after ten seconds, you can close the question; the app
still tells you how it ended. Only the gateway's owner may stop one, so the app has
to prove that it is yours. A gateway the app started knows it, a gateway on another
machine goes by the token or by the key of a paired Mac. Everywhere else it cannot
tell the app from an agent's connection:

| The app's gateway | Can the app stop a ticket? |
| --- | --- |
| Started by the app | Yes |
| On another machine, at its own address, with the token | Yes, unless the gateway asks for paired devices |
| On another machine, and this Mac is [paired](remote-access.md#paired-devices) with it | Yes |
| On this Mac, Run mode **Managed**, and it was running before the app (started in a terminal) | No. Stop the gateway there and press **Restart** in Settings › Gateway |
| On this Mac, Run mode **External** | No, and this Mac cannot be paired with it. Stop the gateway where it was started, then set Run mode to **Managed**: the app starts its own |
| On another machine, through an SSH tunnel | No, and pairing does not work through a tunnel |
| On another machine, through a proxy or Tailscale Serve there, and this Mac is not paired | No. [Pair this Mac](remote-access.md#paired-devices); the gateway has to ask for paired devices (`auth.devices`) |

Where it cannot, there is no button; the page says why. The ticket can then be
stopped in the web console: run `agentos console --unlock` on the gateway's machine and
open the link it prints. It works once, for two minutes, and names an address of that
machine: open it there, or through a tunnel on the same port. If an agent was running a command at the moment the app
connected, the gateway may refuse the page as a whole. Wait for the command to
finish, then press **Reconnect**.

### Tickets that need you

A ticket that waits for you is also in **Needs you** in the toolbar, with why, and in
the count on its icon. A click opens it here, or its change when one is ready for
review. While changes are held for a reason that you have to end, and a ticket waits for
that, one row says so for all of them and leads to the page (see
[When no change is made](github-work.md#when-no-change-is-made)). The app reads this list on every connection and again when the gateway says that
something changed, never on a timer. "Nothing needs you" is said only once the gateway
has answered for both on the connection there is now. If they could not be read,
the list says so and offers **Try again**. The gateway lists at most 100 tickets at a
time, the ones opened last. If it has more, the counts say "at least", and the GitHub
page has the rest.

The app notifies you once for each ticket and reason:

- Only for a ticket that is new since the app knows the list. Neither a start of the app
  nor a new connection announces what waited before. What the same gateway has new after
  a reconnect is still told. Several new ones at once are one notification.
- Requested changes that wait for your setup are one notification for each reason, however
  many there are and whatever joins them, also when the gateway restarts and finds the
  same. A ticket that waits for the same reason after none of the others does is told
  again, and so is the same ticket after a run. If the app connects before a gateway that
  just started has looked at its machine, it can tell you of one that waited before.
- **The agent needs approval** in Settings › Notifications switches it on and off, and Do
  not disturb and the choice for a window in front apply as for the others.
- It says what it is first, then the repository, the number and why. The title comes
  last, in quotes and cut: anybody can write one. With **Show details** off it says none
  of that.

The menu bar item has a row with their number. A click on it opens the page, or the
ticket if only one waits.

The app tells one gateway from another as [the page does](#github-work), by the
repository and the agent's account, and by the address. The list starts empty with each
connection. When another gateway answers, notifications about the last one's tickets
leave the bell and the app's window, though not Notification Center, and what the new
one has waiting is not announced. If the gateway fails to say which one it is, the app
asks again each time it reads the list. Until it knows, it announces nothing after a
reconnect, and a change that is ready opens its ticket. A gateway that names no
repository counts as another one after each new connection.

When more than 100 tickets wait, one that was opened before those listed is not
announced; the GitHub page has it.

### Reviewing a change

An allowed person can ask for a change of the code in an issue once you have switched
that on: see [Changing code](github-work.md#changing-code). Only a gateway on Linux
writes one, as its check needs Linux. One on a Mac answers questions, and a ticket with
such a request says why it waits. This page is for the app on a gateway elsewhere.

A ticket with a change has **Review change**. It opens the change in place of the
page, in this order:

1. **What approving does**: the repository, the branch it goes into and the one it
   comes from, the commit, the pull request, whether anything of it is public, and what
   you asked for if it is your own request.
2. **Check**: how it ended, by the gateway's own record and not by what it printed,
   with the command and the output.
3. **Files**: a list (one tab stop, arrow keys inside) and the changed lines of each
   file, beside each other where the window has room. A file with more than 400 changed
   lines starts closed. The gateway points out files that change what runs by itself or
   the rules agents follow. If fewer or more lines came than it counted, the file says
   so. The lines of a version that was discarded or replaced can be read for 30 days
   from then on, and after that each file says that they can no longer be read. Those
   of a version that was approved once stay, as it may be public.
4. **Texts for GitHub**: every text that would become public, word for word.
5. **Your decision**, last. **Go to your decision** at the top leads there.

Titles, names, lines, output and texts are plain text here too, each drawn inside its
own line. The title, the texts and your own words are set apart as quotes.

If another version replaces the one you read, it waits until you press **Show the new
version**. The page keeps what it read while the app is not connected, and does not say
then what is public. A change belongs to one gateway: when the app goes to another one,
the page goes back to that gateway's tickets.

**Approve and open draft pull request** (or **Approve and update pull request**),
**Ask for changes** and **Discard** each ask once more. What can be done in which state,
and what the confirmation warns of, is the same as
[in the web console](web-ui.md#reviewing-a-change). An approval names the commit and the
digest of the version on the page, and the confirmation shows both in full. An open
confirmation belongs to the version it was opened for: once that moved on, it can only
be closed. A double click never confirms.

- **On a Mac that is paired** with the gateway, an approval is signed. The app then shows
  a dialog of its own with the change, the commit and the digest, and asks for Touch ID
  if this Mac has it. **Settings › Security** has no say in that.
- **On any other gateway** that takes the app for yours, Touch ID is asked for when
  **Confirm with Touch ID** is on. Publishing cannot be undone, so it counts as
  high-risk.
- If that is cancelled, takes too long or fails, nothing is sent, and the confirmation
  says so. Neither is anything sent if, by the time you confirm, another version came,
  another gateway answers, the connection is away, the change was not read again yet, or
  you left the page.
- If the gateway gives no answer for ten seconds, you can leave. A failure is then told
  in a message with the number of the thread.
- After a new connection the page says **Last known**, and the decisions are off, until
  the change was read again.
- If a try had no answer, it may have gone through. The confirmation keeps saying so, also
  when a later try is refused.

Deciding needs the same proof as **Stop ticket**: the table above holds for both. Where
the app cannot give it, you can still read the change, and in place of the decision the
page says why and what to do.

## Workspace panel

The **workspace panel** shows the agent's work while the conversation stays
on screen: **Files**, the agent's workspace, **Browser**, the agent's
browser for this conversation, and **Session**, the subagents this
conversation spawned and what it changed in its workspace. All three are for
looking, not touching: nothing in the panel creates, changes or deletes a
file, and the browser page is a picture you watch while the agent clicks and
types.

- **Where it sits.** In a chat (Chat mode) the panel is a column to the
  right of the conversation, and the composer keeps working beside it. Drag
  the edge between them to size it (340 to 760 px; it remembers the width),
  click the edge to step through 340, 440 and 760 px, or focus it and use the
  arrow keys (⇧ for bigger steps, Home and End for the limits). The chat never
  gets narrower than 560 px: when the window is too narrow for both, at the
  desk (Trading mode), on a Flows page, or when you press
  **Expand over the window**, the panel is shown as a sheet over the window
  instead. **Dock beside the chat** puts it back, and so does Escape when
  you were the one who expanded it. A sheet that is there for lack of room
  closes on Escape; beside the chat, Escape returns to the composer and
  leaves the panel open.
- **How to open it.** The panel button at the right end of the chat's session
  actions, **Files** and **Browser** in the sidebar, ⌘\ (the panel on its
  last tab), ⌘⇧F (Files) and ⌘⇧B (Browser). Pressing a tab's key while that
  tab is showing closes the panel. **Session** is the third tab in the
  panel's header; it has no key or sidebar row of its own, so open the panel
  and pick it (or use the arrow keys on the tabs). Whether the panel is open,
  the tab and the width are kept across restarts.
- **From the transcript.** A finished tool row that read or wrote workspace
  files has a line under it: **Open in Files** and one chip per file (up to
  five), there whether the row is open or closed. A chip opens that file, or
  that folder, in Files. A path outside the workspace, or a hidden one, only
  says so, and a row whose tool failed has no chips. When the agent used its
  browser, the last browser row of that reply has **Open in Browser**.
- **Which agent.** The panel follows the conversation on screen, including a
  new one not sent yet, and that conversation's agent: a chat with the
  `research` agent shows `research`'s workspace and that chat's browser. The
  agent's id is in the panel's header; in a panel narrower than about
  410 px only the agent's mark is left there, with the id in its tooltip.
  With no conversation open, Files
  shows the `main` agent, and Browser and Session ask you to open a
  conversation.
- **Other sheets.** Opening Scheduled jobs, Skills or Settings closes the
  panel when it is a sheet, and leaves it where it is when it is beside the
  chat.

### Files

The folder tree and the selected file, side by side when the panel is wide
enough (the sheet), else one at a time with a Back control.

- **Previews.** Markdown renders (switch to **Source** for the raw text),
  text and code show with syntax colouring, images display to fit, and PDFs
  draw page by page. Text previews stop at 1 MB, images at 20 MB and PDFs at
  30 MB. Anything else says it has no preview. **Download** saves the file.
- **It keeps up.** When the agent writes a file (`write_file`, `edit_file`,
  `apply_patch`, a command it ran), the tree and the open file refresh on
  their own. **Refresh** re-reads everything that is open.
- **What is left out.** Hidden files and folders (names starting with a dot,
  such as `.env` and `.git`), keys and certificates, credential files,
  databases and lock files are neither listed nor openable. Links are listed
  but never followed, so nothing outside the workspace can be reached through
  one.
- **Nothing in a file runs.** An HTML or SVG file is shown as source or as a
  still image. A Markdown file's remote images are not loaded; a link to each
  is shown instead, since loading one would tell its host the file was opened.
- **Folders load as you open them**, 500 items at a time, so a large project
  folder does not slow the panel down.

### Browser

The page the agent's browser has open in this conversation, as a picture
refreshed every two seconds while the tab is showing, with its open tabs, an
address field, back, forward and reload. Typing an address and pressing
Return sends the agent's browser there; **Open in your browser** opens the
same address outside the app. Clicks and typing on the page stay with the
agent. Nothing is polled while the tab, the panel or the window is hidden.

When there is no picture to show, the tab says why and what to do: the
browser is turned off or not installed on the gateway's machine (with the
command to install it), attach mode is waiting for your consent in the
gateway configuration, no browser is running yet (with **Start browser**),
or the page is on a private address and is not pictured.

### Session

What the conversation did beyond its transcript, in two groups. It is the
same view as the web console's [Session tab](web-ui.md#session-tab), drawn
with the desktop's own controls. For the subagent lifecycle behind it, see
[`architecture.md`](architecture.md#subagent-lifecycle-and-the-session-panel).

![The Session tab beside a chat whose transcript shows the three finished subagents' cards: Changes +83 −6 and the same three subagents, each with the avatar its card has](assets/desktop-session-panel/desktop-session-panel-dark.png)

![The same window in the light appearance](assets/desktop-session-panel/desktop-session-panel-light.png)

- **Environment.** One row, **Changes**, with the lines added and removed in
  the agent's workspace since this conversation's first checkpoint
  (`+83 −6`; the removed count is left out when it is zero). It reads
  **None yet** before the first change, **Off** when checkpoints are turned
  off and **Unavailable** when the gateway could not count them. Press it to
  see the changed files (added, modified, deleted, renamed; binary files are
  marked) and the selected file's diff, with added and removed lines
  coloured. The file list sits above the diff beside the chat and next to it
  when the panel is 620 px or wider (the sheet). A diff too long to show in
  full says so, a binary file has no lines to compare, and a conversation
  that changed files in several workspaces shows each file with its
  workspace's short name in front (`api/src/app.py`), never a path on the
  gateway's machine. **Refresh** recomputes the changes; the back arrow
  returns to the overview. The diff's line numbers take notes as in the Web
  UI ([line notes](web-ui.md#session-tab)): click a number, Shift-click another
  in the same hunk for a range; notes are kept by the gateway, show as
  outdated when their lines are gone, and **Send N notes** shows the
  unresolved ones, of every file, as the exact message it will send; **Send**
  sends it to the conversation once.
- **Subagents.** One row per run the conversation spawned, in the order they
  were spawned: the subagent's own avatar with a status badge (queued,
  running, done, failed, cancelled), its label (cut with an ellipsis; hover
  for the whole label, the status and the agent), and how long it ran. A
  running subagent's badge pulses and its time counts up by itself; finished
  rows are dimmer than the ones still going. Click a row, or focus it and
  press Return, to open that subagent's conversation; Back returns to the
  one you came from. Up, Down, Home and End move between rows. A long list
  loads 100 at a time: the next page loads by itself once when **Show more**
  scrolls into view, and after that on a press.
- **The avatar** is a small robot face on a coloured tile, drawn from the
  subagent's session key and from nothing else: the same subagent has the
  same face every time, whatever the other subagents are and however many
  have loaded, here, on the card the transcript shows when it finishes, and
  in the web console. Two subagents can share a tile colour; their faces
  tell them apart. Nothing is downloaded for it. It is decoration: VoiceOver
  reads a row as its label, its status and its duration. (A coding harness's
  card in the transcript keeps the harness's own mark.)
- **It keeps up.** The list refreshes when a subagent starts, changes state
  or finishes, and the changes after each of the agent's tool calls, with a
  slow poll behind both while the tab is showing. Nothing is polled and
  nothing ticks while the tab, the panel or the window is hidden. With
  **Reduce motion** on in System Settings the running badge does not pulse.
- **When something is wrong.** A failed load says so with **Try again**. A
  conversation not sent yet simply has no subagents and no changes.

| Nine subagents in mixed states | The same list, light | Changes with a diff open |
| --- | --- | --- |
| ![Nine subagents: done, failed, cancelled, running and queued, dark](assets/desktop-session-panel/desktop-session-avatars-dark.png) | ![The same list in the light appearance](assets/desktop-session-panel/desktop-session-avatars-light.png) | ![The changed files above the selected file's diff](assets/desktop-session-panel/desktop-session-changes-dark.png) |

| No subagents yet | A 340 px panel (the agent's mark stands for its id) | Changes at 340 px | Two workspaces |
| --- | --- | --- | --- |
| ![Empty Session tab](assets/desktop-session-panel/desktop-session-empty-dark.png) | ![The list in the narrowest panel](assets/desktop-session-panel/desktop-session-narrow-dark.png) | ![The changes view in the narrowest panel](assets/desktop-session-panel/desktop-session-narrow-changes-dark.png) | ![Changes of a conversation with two workspaces](assets/desktop-session-panel/desktop-session-changes-multiroot-dark.png) |

Expanded over the window, the file list and the diff sit side by side:

![The changes view as a sheet, light appearance](assets/desktop-session-panel/desktop-session-changes-wide-light.png)

These pictures are the app's interface rendered in Chromium on Linux against
a scratch gateway with seeded sessions, not captures of the macOS app: they
do not show the window's vibrancy, the traffic lights and their inset, the
system font (San Francisco) or macOS scrollbars.

The files, the browser and the session come from the gateway, so against a
[gateway on another machine](#using-a-gateway-on-another-machine) you see
that machine's workspace, browser and subagents. Files needs a gateway from
2026.11.26 on and Browser one from 2026.11.27 on; an older gateway shows a
note asking for an update instead of a broken view. Session works with an
older gateway too: one that cannot list a conversation's subagents has them
listed from the 200 most recent conversations (with a line saying so), and
one that cannot count workspace changes has no Environment group.

## Quick Ask

Press **⌥ Space** in any app to open a small prompt over it, the way
Spotlight works. Type a question and press **Return** to ask it in a new
chat, or **⌥ Return** to add it to the chat the window was on (or the last
one you opened). AgentOS comes forward on that chat with the reply
streaming. **Escape** or a click elsewhere closes the prompt without
sending; what you typed is still there next time.

Settings › Behaviour › Quick Ask turns the shortcut off or moves it to
⌃ Space or ⌘⇧ Space. If another app already uses the key, the pane says
"Unavailable"; choose another one. The prompt works while the app is
running, even with its window closed. A question asked while the gateway is
stopped waits in the chat and is sent once the gateway is running again.

## Runtime status and what needs you

The toolbar's status capsule shows the same runtime truth as the Web UI's
status button at the bottom of the rail: **Ready**, **Degraded**, **Connecting**, **Blocked**,
**Offline** or **Unknown**, with how fresh the view is (`Live · 12 s`,
`Snapshot · 3 min`, `Unavailable`). Click it for the reason and one way
forward. Because the app runs the gateway, a stopped gateway reads Offline
and offers **Start gateway** (an external gateway offers **Retry
connection** instead: the app never starts or stops a gateway it does not
manage).

The tray icon beside it opens **Needs you**: approvals of every kind, agent
questions (`ask_user`), subagent and coding-agent runs that ended and
scheduled runs that failed or were held back for quota (the gateway's
`activity.inbox`, with **Mark read**, shared with every console), and
runtime issues in one list, with a count on the icon.
[GitHub tickets that need you](#tickets-that-need-you) are in it too, each a link to
the GitHub page. Rows use the same
state glyphs as the Web UI (working, needs you, done, failed, idle), and a
conversation with a pending approval or question shows the "needs you" hand
in the sidebar. Approve, deny, pick an answer or type a reply right there; the same
command waiting in several sessions is grouped ("Seen in N sessions") and
each occurrence links to its session. Runtime issues come from the doctor
and the connection: open the fix steps in place, jump to the right
Settings section, dismiss for this session, or **Restart gateway**, which
asks before restarting. An order, DCA plan, price trigger or list of paired
devices that failed the gateway's integrity check is one of them too, and stays
as it does in the [Web UI's Inbox](web-ui.md#attention-inbox). Questions are collected from the sessions this
window has open; the gateway does not list unanswered questions.

### Setup requests

An agent's setup proposal (`propose_setup`, see
[`agents.md`](agents.md#set-up-agents-from-chat)) shows as a card above the
composer of the chat that asked, and in **Needs you** (counted on the tray icon).
The card has the same content as the web console's: the agent's summary in a
set-apart "not verified" box, risk notes, operations, agents with avatars and
channels, the exact diff, the requester, a countdown and the result states
(applied with **Restart now**, denied, failed, expired, out of date with **Ask the
agent to propose again**). The logic is shared with the console under
`frontend/src/lib/`; the components are the desktop's own. The app decides with
its own owner secret (proof that it is you), so there is no unlock step for a gateway it started. Against
a gateway it did not start (External mode) the buttons stay disabled and say why;
decide in the web console with `agentos console --unlock`. Edit is not offered on the
desktop yet. When you ask an agent for a setup change in the app's own chat and the
session has full access, the gateway applies it at once and the chat shows an
**Applied** card instead: who asked and where, the changes, **Restart now** when one is
needed, and **Undo** (it says which paths and does nothing when the config changed since;
an undone team keeps its workspace folders on disk). The app counts as you for a
gateway it started, so no unlock is involved; a request that is not yours, or a restricted
session, still gets the approval card. See
[`agents.md`](agents.md#set-up-agents-from-chat).

![Desktop: an Applied card with Undo](assets/setup-approvals/desktop-card-applied-undo-dark.png)

![Desktop: the same card after Undo](assets/setup-approvals/desktop-card-undone-dark.png)

These two are the desktop renderer in a Chromium browser against a scratch gateway (the Electron shell was not run, and the card reads "in the web console" because that browser presents the gateway's owner secret rather than the app's spawn secret). The same cards show "Approve here: chat channels can't approve this", who
decided a request from a chat, and **Approve from email** (a one-time code, shown
once). In External mode the Trading Desk also stops writing its own agent
(`agents.create/update` and its prompt files): that registry is yours (the gateway owner's), so
the desk runs on the gateway's defaults until the gateway is one the app started.

![Desktop: a request only the console may decide](assets/setup-approvals/desktop-card-console-only-dark.png)

![Desktop: a request approved from Telegram](assets/setup-approvals/desktop-card-approved-from-chat-dark.png)

![Desktop: Approve from email shows a one-time code once](assets/setup-approvals/desktop-card-email-code-dark.png)

Nothing here was run on macOS: the screenshot is the renderer in Chromium on Linux.

![A pending setup request above the chat's composer in the desktop renderer (Chromium on Linux)](assets/setup-approvals/desktop-card-pending-dark.png)

## Notifications

The app notifies you when a reply finishes or fails, when an approval is
needed, when a [GitHub ticket needs you](#tickets-that-need-you), when a scheduled job
runs, and when the gateway stops on its own.
While you are watching the session in question it only plays the sound. The
toolbar bell keeps recent notifications, a Do not disturb switch (30 min,
1 h, 3 h, until tomorrow 9:00) and a sound toggle. Settings › Notifications
holds the per-event switches, the minimum reply length, the sound, and the
Dock badge and bounce. If nothing shows, check that AgentOS is allowed in
System Settings › Notifications and that no Focus mode is on.

## Settings

Open Settings with ⌘, or the toolbar gear. Escape or **Done** closes it. The
first time after the app starts, Settings opens on **Overview**; after that it
reopens on the section you last used. The rail on the left lists every
section with its icon. Type in its search field to narrow it: it matches
section names and the words for what is on each page, such as "telegram",
"dark mode", "text size", "uniswap", "slippage", "grok" or "api key", every
word in any order ("brave key" works); the best match comes first and Return
opens it. A dot marks a section that needs you: no provider yet, or something
switched on that cannot work, such as a missing key.

| Group | Sections |
| --- | --- |
| (top) | Overview |
| Agent | Providers, Pilot Router, Memory, Capabilities, Skills, MCP, Agents, Approvals, Channels, Environment, Trading |
| App | Gateway, Appearance, Notifications, Security, Behaviour, Shortcuts |
| More | Advanced, About |

Each page starts with its state and its one main action; settings most
people never change sit under a fold (**Advanced**, **Fine-tuning**).
Providers, Pilot Router, Memory, Capabilities, Channels and Trading edit the
gateway's own configuration through the same guided writes the Web UI uses.
An unsaved edit in Memory or Capabilities stays in its form when you go to
another section and come back; a key pasted into Capabilities is forgotten
when Settings closes.

- **Overview** is the setup checklist. Required: **Gateway running** and
  **Provider and model**. Recommended: model routing, memory, web search,
  image generation, voice, search on X, channels, skills, environment
  variables, a trading wallet (while trading is on) and updates (once the app
  has checked for them). Each row says what is in place now, and its button
  (Set up, Fix, Review) lands on the place that changes it, with the keyboard
  there too. The head says where setup stands in one line: how many required
  steps are left, else "Required setup done" with how many things need fixing
  or how many optional ones remain, and "All set" only when nothing is left.
  The hero says the same thing in words: the required step first, else what
  is broken (one is named with its fix; several are counted, the first one
  leading), else a suggestion for the next optional step.
- **Providers** leads with the active provider: its key, the **Test key**
  result, the default model, the thinking level and the connection. A refused
  key is explained in one sentence, with the provider's own message under it
  to copy. Below, **Switch provider** lists the others with a filter; picking
  one opens its setup in place, and nothing changes until you save. With no
  provider yet, the list comes first with the recommended one marked.
- **Pilot Router**: the routing mode as cards that each say what they do
  (Pilot, LLM judge, Jev, Off) with the judge model or TypeSafe key a mode
  needs, the tiers (model and thinking per tier, one of them the default),
  and the safety net, high-risk floor and translation cap under
  **Fine-tuning**. Changes wait in one save bar for the page.
- **Memory** is where the agent's memory is set up, in four tabs: Remembered,
  Knowledge, Try it and Setup.
- **Capabilities** sets up web search, search on X (Grok, with an xAI key or a
  SuperGrok login), image generation and voice, under a strip that says which
  service answers each one and whether its key is in place. **Test search**
  runs one real search with the saved web search settings; a failure is said
  in one sentence (key rejected, request refused, too many searches, no
  answer in time, not reachable), with the service's own message behind
  **Show details**. Numbers are checked against what the engine accepts
  (results per search 1 to 20; X search timeouts 30 to 300 and 30 to 600
  seconds, 0 to 5 retries), and an empty one is refused rather than saved as
  a default. Switching a capability off says so ("Search on X is off.").
- **Skills** opens on a summary strip (installed, ready, needs setup, offered
  to the agent); **Needs setup** opens the Skills panel on those skills, and a card lists
  where skills come from.
- **MCP** shows the [MCP servers](mcp.md) the gateway connects to: transport,
  state, sign-in, the tools each one registered (with the server's own name
  for each) and, for a server that is down, the last error and the next
  attempt. **Use MCP servers**, each server's switch and **Remove** wait for
  **Save**; nothing is connected or disconnected before that. A disabled
  server keeps its settings and is never connected. **Disconnect** is for now
  only: the server stays enabled, and the gateway connects it again when it
  next starts. **Sign in** opens the provider's page in your browser, which
  returns to the gateway's web console; that page finishes the sign-in and the
  app shows the new state, or why it failed. If the console asks for the gateway's token on the
  way back, enter it there. **Cancel sign-in** ends one you do not want to
  finish, and one that is not finished ends after 10 minutes. Where the app
  does not find the console at `/control`, it says so: sign in from the web
  console then. **Sign out** deletes the saved sign-in from the gateway and
  disconnects the server. If the configuration changed while you were editing, the page
  says so and saves only after you confirm. **Add server** and **Edit** open a
  form for a local program, SSE or Streamable HTTP, with the same presets as
  the Web UI. **Apply** puts the change on the page, and it too waits for
  **Save**. Saving a local program runs its command on the gateway's computer,
  which the form says. For a local program the form also has the working
  directory and the environment, shown as dots until you ask; leave a saved
  secret at `[redacted]` to keep it. For every server it has the timeouts,
  [deferred loading](mcp.md#deferred-tools) and the
  [tool filter](mcp.md#tool-filters): **Allowed tools** and **Blocked tools**,
  one pattern per line on the server's own tool names. An empty **Allowed
  tools** allows all, and a blocked tool stays blocked even if it is allowed
  too. Editing keeps what the form does not show, and a changed server
  that is enabled is connected again. Rename a server and remove another one in
  two saves. Removing a server, renaming it or giving it another URL also
  deletes its saved sign-in.
- **Agents** is the Web UI's Agents screen inside the app: every agent the
  gateway runs under a summary strip (agents, custom, switched off), each
  with its ID, model, tools and skills. **New agent** opens a sheet for the
  ID, display name, description, tools, **Subagents at once** (how many
  children one of its sessions runs at the same time; blank follows the
  [gateway default](configuration.md#subagent-lanes)) and whether it is
  enabled, with the workspace and agent directory under **Advanced**;
  **Edit** reopens it for
  an agent of yours with the ID locked and saves only the fields you changed,
  and closing a sheet with unsaved edits asks first. **Delete** asks first and
  keeps the agent's sessions. The built-in `main` agent cannot be edited:
  **Customize** starts a new agent from it. The Trading desk's own agent is
  listed as app-managed and is not edited here. **Chat** starts a new session
  with that agent and closes Settings. Agents are yours to change: connected
  to a gateway the app did not start, the page is read-only and says how to
  change that. A search field appears once there are six agents or more.
- **Approvals** sets the default [permission mode](approvals-and-permissions.md#permission-modes)
  of the connected gateway (`permissions.mode`): Ask, Auto or Bypass
  permissions, the same setting as in the Web UI. Nothing is written before
  **Save**, and making Bypass permissions the default asks once more. Chats set
  to Default follow it; a chat or scheduled job with its own mode keeps it. The
  gateway needs a restart to apply it, and the page says so until then. If the
  configuration changed while you were choosing, nothing is written until you
  confirm. Requests that wait for your answer are not on this page: they stay
  in their chat and in **Needs you**.
- **Trading** carries its on/off switch in the page head and opens on a
  summary strip: the wallets, the amount above which the agent asks you, and
  the daily cap. Below: the swap route (the AgentOS DEX, with **Test
  connection**), the networks and their RPC endpoints (saved as `RPC_BASE_URL`
  and `RPC_ROBINHOOD_URL` in `~/.agentos/.env`; an empty field uses the public
  endpoint), the vault (where it
  lives and whether it unlocks automatically or asks each time; changing that
  asks for the vault password), and the agent's limits (ask-me-above amount,
  daily cap, approval timeout, default slippage). When the gateway does not
  take trading changes from this window, the page says so and is read-only.
  With automatic unlock, the key that opens the stored vault password is kept
  by the app in the macOS keychain and handed to the gateway it starts, not
  left in a file: the first start after an update moves an existing vault onto
  it. If the keychain entry is ever lost the vault stays locked until you
  unlock it once with the vault password. A gateway you start from a terminal
  does not have the key; unlock there with `agentos wallet unlock`.
- **Gateway** shows whether the gateway runs and where, with Start, Stop and
  Restart when the app manages it and a link to the web console. Run mode is
  Managed (recommended) or External. The address (protocol, host, port) and
  the auth token fold away while a managed gateway is on its defaults; the
  command-line tool a managed gateway launches from is below them.
- **Appearance** holds the theme (Auto, Light, Dark), the colour palette,
  the UI scale (⌘ + and ⌘ − step it, ⌘ 0 resets), reduce transparency and
  the optional pet mascot.
- **Notifications** carries its master switch in the page head, with
  **Send a test**. It holds what happens while the window is in front
  (nothing, a banner in the app, or a system notification), Do not disturb,
  whether notifications show details, which events notify (a reply finishes,
  a reply fails, the agent needs approval (or a GitHub ticket needs you), a
  scheduled job runs, a swap
  settles, the gateway stops on its own), the sound, the Dock badge and
  bounce, and a link to the macOS permission.
- **Security** holds **Confirm with Touch ID**: Off, high-risk approvals, or
  every approval (and every click that trades or may spend). With it on, the
  desk asks for a fingerprint before it approves, trades or fires anything,
  and cancelling the prompt sends nothing. Approving
  [a change for GitHub](#reviewing-a-change) counts as high-risk. It shows whether
  this Mac's sensor is ready and has **Try the prompt**.
- **Behaviour** holds open at login, what to open at launch (Home or the last
  session), stopping the gateway on quit, Show in menu bar, Quick Ask (its
  global shortcut on or off, and which keys), Return vs ⌘Return to send, and
  the sidebar width (with a reset).
- **Shortcuts** lists every key the app answers to.
- **Advanced** has the app settings file, the app logs and the gateway
  configuration file (open or show in Finder), **Copy diagnostics**, and
  under **Start over** reset all app settings, reinstall the engine and remove
  the engine, each of which asks first.
- **About** has an **App** card and an **Engine** card (a **Gateway** card for
  an external gateway, updated on its own host), and the runtime versions and
  links.

Channels is the Web UI's Channels screen inside the app: every messaging
adapter the gateway is configured with (Telegram, Discord, Slack, Email), its
live status, when it connected and how often it has been restarted, under a
summary strip whose **Needs attention** and **Pairing requests** figures jump
to the channel they count. With no channel yet the page is one empty state
with **Add channel**, which opens a sheet built from the gateway's adapter
catalog: pick the adapter, paste what it needs, save; **Configure** reopens
it for an existing channel with the adapter and name locked, and a secret
left blank keeps the one already stored. Each card has an Enabled switch,
Restart and Remove, and a Telegram card lists who is waiting to pair and who
is in, with Pair, Deny and Disconnect. Changes to the configuration restart a
gateway the app manages so they apply at once; with an external gateway the
pane only says to restart it on its host, with no **Restart gateway** button
(the app does not run that process). Providers and Router do the same.

Environment is the Web UI's Environment screen inside the app: every variable
the gateway, its providers and your skills read, grouped by what uses it,
under a summary strip (set, missing, shadowed by the shell; **Set** and
**Missing** filter the list to those variables), with a search field and an
All / Missing / Set / Custom filter. Set, replace, import from a source that
already holds the credential, or remove a variable in `~/.agentos/.env`;
**Add variable** stores one of your own. Listings show a secret masked (its
first and last four characters, or only dots when it is short) and a plain
setting as it is. Showing a secret in full asks first, is rate limited by the
gateway, and hides again after 30 seconds. **Open Environment** next to a
missing key in Capabilities or Memory opens this page searched to that
variable.

## Updates

The app and the engine update together from one release.

- New releases show up as an **Update** pill in the toolbar and a single
  notice. Nothing downloads or installs until you click: **Update** updates
  the engine in place, then downloads the app; **Restart** installs it. The
  pill stays until the release is fully applied.
- The app looks for a release on its own 15 seconds after launch, whenever
  its window comes to the front or the Mac wakes from sleep (at most once a
  minute) and once an hour, so
  a release published while the app sits in the background can take up to an
  hour to appear. **Check for updates** in Settings › About looks right away.
- Settings › About has an **Engine** card and an **App** card. Each shows
  the running version and a **Latest** row with the newest version ("Not
  checked yet" before the first check) and, while the app downloads, the
  download percent beside it.
- An engine update restarts the gateway, so it goes through a preflight
  in Settings › About first: running sessions, scheduled jobs due in the
  next 10 minutes, and pending approvals. A pending approval blocks the
  update (with a way to **Needs you**); running work only warns, and the
  update starts once you confirm (**Update anyway**). The notice's
  **Update** opens that preflight too.
- Scheduled jobs the gateway reports as degraded carry a **Degraded** chip
  with the failure streak, and the last error, in the job's detail pane.
- After `agentos upgrade` in a terminal, the app offers **Restart gateway**
  so the running gateway picks up the new engine.
- With an external gateway (Settings › Gateway › Run mode External) the
  engine on this Mac is not the one running, so it is left out: no
  **Update** for it, no **Restart gateway**. Instead, when the connected
  gateway runs an older release than the latest, the toolbar shows
  **Gateway outdated** and About has a **Gateway** card with only its
  running version and the latest. There is no button: update the gateway on
  its own host (`agentos upgrade`, or pull the new image) and restart it
  there. The App card updates as usual.

## Keyboard Shortcuts

The full list is in Settings › Shortcuts (⌘/). Wherever AgentOS and the
Claude desktop app share an action they use the same keys; AgentOS's own
sheets and pages (Skills, Scheduled jobs, the trading desk, GitHub work) keep
keys of their own.

| Keys | Action |
| --- | --- |
| ⌥ Space (from any app) | Quick Ask (Settings › Behaviour) |
| ⌘N | New session |
| ⌘⇧O | New chat in this agent |
| ⌘, | Open settings |
| ⌘/ | Show keyboard shortcuts |
| ⌘B | Show or hide the sidebar |
| ⌘⇧K | Search sessions |
| ⌘[ / ⌘] | Go back / go forward |
| ⌘⇧[ / ⌘⇧] | Previous / next session in the sidebar |
| ⌘\\ | Show or hide the workspace panel |
| ⌘⇧F | Open files |
| ⌘⇧B | Open the browser view |
| ⌘⇧S | Open skills |
| ⌘⇧J | Open scheduled jobs |
| ⌘⇧T | Switch Chat / Trade |
| ⌘⇧G | Open GitHub work (while the gateway has it) |
| ⌘+ / ⌘− / ⌘0 | Larger UI / smaller UI / actual size |
| Escape | Stop the current reply, or close a sheet (beside the chat, the workspace panel hands focus back to the composer) |
| Return (or ⌘Return) | Send; the other key adds a new line (Settings › Behaviour) |
| ↑ / ↓ | Previous or next message you sent |
| / | Slash commands |
| ⌘Return (Trade) | Press the focused ticket's, sheet's or card's action: review, swap, bridge, send, approve (never a destructive button) |

## Troubleshooting

- **"The gateway is not running."** Start it from the sidebar, or open
  Settings › Gateway for Start, Stop and Restart and the endpoint. See
  [Gateway](gateway.md).
- **"Gateway exited with a configuration error (exit 78)."** The gateway the
  app started refused its configuration (a config file that does not parse
  or validate, a migration that cannot apply). The app does not change your
  configuration: `agentos doctor` has no automatic fix, so the app runs
  `agentos doctor --json` once to name the problem (the first error finding
  and its fix command appear in Settings › Gateway and the sidebar tooltip),
  retries the start once in case it was already fixed, and then shows the
  error. Fix what doctor names, then press Start.
- **Gateway shows "starting" for a few seconds.** The app reports the
  gateway running once its `/ready` probe answers, after the channels have
  started; until then the chat keeps connecting on its own.
- **Install failed.** The failure screen offers Retry, Copy output and Show
  log in Finder; the log is in `~/.agentos/logs/bootstrap-<timestamp>.log`.
- **Copy diagnostics** in Settings › Advanced copies a report with the
  gateway token redacted, for a bug report.

For building the app from source, see
[`desktop/README.md`](https://github.com/use-agent-os/agent-os/blob/main/desktop/README.md).

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
