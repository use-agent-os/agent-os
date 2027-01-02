# Web UI

The AgentOS Web UI is the local control console for setup, chat sessions,
approvals, channels, logs, agents, usage, and operational status. It is the
best surface when you want browser-based chat, visible tool activity, durable
approvals, and a quick view of runtime health.

## Start the Web UI

Run the gateway in the foreground:

```sh
agentos gateway run
```

Open:

```text
http://127.0.0.1:18791/control/
```

Or start a managed background gateway:

```sh
agentos gateway start --json
agentos gateway status
```

The default gateway binds to `127.0.0.1` for safety.

For gateway lifecycle, host/port, and exposure details, see
[`gateway.md`](gateway.md).

## React bundle and development

Published AgentOS wheels contain a prebuilt React/Vite Control UI. The gateway
serves that single application for the base route and every deep link; there is
no legacy-console fallback. The SPA shell is never cached, while
content-hashed assets are cached immutably.

A source checkout must build the browser bundle before starting the production
gateway:

```sh
python scripts/build_control_ui.py build
npm --prefix frontend run check
```

The shared build command requires Node.js 22 or newer, performs the clean npm
install, builds and verifies the bundle, and generates its exact third-party
license ledger. The source-install scripts perform it automatically. If a
checkout is started without a bundle, the Control UI returns an actionable
`503` instead of a blank page or a different interface.

Gateway boot and `agentos doctor` also warn when a checkout's bundle is older
than its frontend sources (`gateway.control_ui.dist_stale`). The warning is
advisory: it never blocks serving the existing bundle and never degrades
overall health status, because source mtimes are a hint rather than an oracle —
`git checkout` and `git pull` rewrite them, so a freshly built bundle can be
flagged. Rebuild with `python scripts/build_control_ui.py build`; `agentos
doctor` clears on the next run, and a gateway restart clears the boot-time log
line. Wheel installs ship no frontend sources and are never flagged, and the
check is skipped entirely when the Control UI is disabled.

A real-browser UI audit is opt-in and never part of the default test run. It
boots two `agentos gateway run` processes on throwaway state directories (the
default base path and a custom one) and checks every destination at 360, 768
and 1280 px in light and dark: page-level horizontal scroll, a document
that scrolls at all (the shell is the viewport; only its panes scroll, and
wheeling past a pane's end must not move the shell), console and
network errors, axe-core (serious and critical violations fail), content
clipped to zero size, interactive controls pushed outside the viewport or cut
by a clipping box, a page header description squeezed beside its actions on a
phone, segmented-control text off centre in its box, target sizes, a
keyboard-only pass (visible focus at
3:1, no trap outside modals, Escape closes the top layer and focus returns to
the opener), menus, the approval tray, the pane and the phone's bar in windows
too low or too narrow for them, reduced motion, forced colors, deep links with reload, and legacy
redirects. Screenshots and `results-*.json` land in `/tmp/agentos-ui-audit`:

```sh
npm --prefix frontend exec -- playwright install chromium
AGENTOS_WEBUI_UI_AUDIT=1 uv run pytest tests/functional/test_webui_ui_audit.py -q -s
```

`AUDIT_ONLY` (`matrix`, `targets`, `keyboard`, `cramped`, `motion`, `forced`,
`deep`) and `AUDIT_VIEWPORTS` (`360`, `768`, `1280`) run a subset.

For hot reload during frontend work, run the gateway and Vite together:

```sh
agentos gateway run
npm --prefix frontend run dev
```

Vite serves `/control/` and proxies the gateway API, the WebSocket, the root
approvals REST routes and the `/ready` probe the truth badge reads (point it at
another gateway with `AGENTOS_GATEWAY=http://127.0.0.1:<port>`). Production
builds use relative assets plus a server-provided runtime base, so custom
non-root mounts such as `/console/` work without rebuilding. Root, `/api`, and
`/ws` mounts are rejected because they overlap the gateway's public endpoints.

### Conventions for console controls

- **Disabled with a reason, never hidden or silent.** A control that cannot
  be used right now stays where it is, disabled, with the exact reason next
  to it ("The gateway is offline. Reconnect to use this."). The checks are
  headless and shared with the desktop app (`frontend/src/lib/disabled-reason.ts`:
  `gate(requireConnection(state), requireScheduler(down), …)` returns
  `{disabled, code, reason}`); the console renders the reason with its
  `DisabledReason` wrapper. A transient busy state is not a reason; a
  spinner already says that.
- **Motion has a job and a budget.** Animation shows where something came
  from, where it went, confirms an action, shows live status or guides the eye
  on arrival; only live-status indicators loop. Interface transitions (hover,
  press, state changes, overlays and panels) take at most 300 ms; entrance
  choreography (a page or section arriving, spring-eased pops, a staggered
  list) at most 450 ms in total, duration plus stagger. Exits are never
  slower than their entrances. Durations and easings are tokens in
  `frontend/src/web/styles/tokens.css`, never literals in a component. CSS
  moves most of the console, and `styles/motion.test.tsx` enforces the budget
  there. Motion for React moves what CSS cannot: the mark that glides from
  item to item of a menu (`Mark`), the rows of a list that come, go and
  change places, and what else comes and goes (`Rows`), a part one opens and
  closes (`Fold`, `Unfold` for one that is there only while it is open, and
  `DetailsBody` in a `<details>`), and the entrance of a page, a conversation and
  what the phone's bar opens (`useEntrance`). All of that is in
  `frontend/src/web/motion/`, with every number in `presets.ts`
  (`presets.test.ts` holds those to the tokens), and an eslint rule stops any
  other file of `src/web` from importing the library. It loads after the first
  paint. Until then, and under reduced motion, the mark, a row and a page are
  at once where they belong, and a row that goes is gone at once. A row on its
  way out cannot be clicked or focused. Where one part closes as the next one
  below it opens, the row that was pressed stays in its place, as far as the page
  can scroll. Of two presses the last one counts. The first scroll by the reader ends
  that for good: from then on the browser keeps what one reads, and what a part loads
  has its height at once. Under reduced motion everything else
  is instant too (no delays either), except a slow opacity pulse on running
  indicators.
- **A list shows what changed in it.** A row that goes closes its gap, a new one
  makes its room, and one that moves up fades in where the others made room. In
  the table of the Sessions page a row fades, and then the gap closes in one
  step. That holds for both lists of sessions, **Scheduled jobs**, the **Task
  Manager** and, in Settings, for agents, channels and who is paired with them,
  MCP servers, skills, memory, the environment, learned habits, paired devices
  and remembered browsers. The first rows, the result of a filter, a sort or
  **Show more**, and a change of more than four rows are there at once. When a
  page opens, its lists and sections come in with it, not one by one.
- **One mark to a menu.** What shows the current item of a menu (tabs, a
  segmented control, a list of links, the palette) is a `Mark` drawn inside that
  item, with `Marks` around the menu (`frontend/src/web/motion/Mark.tsx`). It
  glides to the next item and never to another menu. Its colour is `--mark`; an
  item of the menu is positioned and makes no stacking context.
- **The answers of a request never move by an animation.** What holds them (the
  composer's panel, the approval tray, the Inbox, a page) only fades. When a row
  of the Inbox or a notice above the page comes, opens, closes or goes, what is
  below it is in its new place at once, and so are the channels in Settings while
  someone waits to be paired with one. A resolved request keeps its place while it
  fades, and the next one opens when it is gone. `motion/requests.test.ts` and
  `motion/lists.test.tsx` check it. A part that opens on a page where a request waits
  (an approval in Settings, a channel someone waits for, an automation to approve)
  opens at once (`Steady`, `motion/folds.test.tsx`). In a chat what waits for an answer says so
  (`useSteady`), and until it is answered no part, row or attachment in that chat
  moves: one that was on its way arrives. Only a new message and new text still come
  in, by opacity and `transform`, which move nothing beside them.
- **One look for boxes and fields.** A page is made of boxes (`box`, or `Card`): the
  ground of the Sessions pane and a 24 px corner, without an edge, a shadow or a
  lift. Its inner margin is `px-box`, 24 px and 18 px on a phone. What lies inside a
  box or a dialog is a `well`, a soft ground with a 16 px corner; a list there keeps
  its hairlines, and an empty state has no ground. Where one types is a `field`: a
  ground one step stronger than a button, a pill, or an 18 px corner when it has
  several lines. Focus is its ring, an error its red edge, and a locked one has a
  dashed edge and no ground. With more contrast a field has its edge again, and forced
  colours draw that of boxes, wells and fields. What is a box itself and has the focus
  shows the ring.
  All of it is in `styles/base.css` and `styles/tokens.css`; `styles/boxes.test.ts`
  fails when a stylesheet or the classes of one element give an edge to a surface (what
  stands beside `box` or `well` in the markup, or has a ground of theirs), or a stylesheet
  draws a shadow that is not inset, and names who may; `styles/tokens.test.ts` holds the
  contrast.
  Only what floats over the page (menus, dialogs, toasts, the approval tray, the side
  panel when it lies over the conversation) has a shadow.
  The chat is made of the same boxes and wells. In a conversation the boxes have a
  quieter ground (`--quiet-box`): in the dark theme that of the composer's panel is for
  what waits for an answer. Your message has a tint; a table and a quotation in a reply
  have only their lines. The line numbers of a file stay in place over long lines, so
  the ground there is opaque (`--well-solid`).
- **Every RPC method the console calls is listed** in
  `frontend/src/lib/required-methods.ts` (the desktop's extra ones in
  `desktop/src/renderer/src/lib/required-methods.ts`). A vitest fails when a
  literal `rpc.call('…')` is missing from the list, and
  `tests/test_console_required_methods.py` fails when a listed method is not
  in the gateway's advertised `features.methods`. Names built at runtime are
  listed by hand.

## Layout and routes

The console is chat-first. On screens 768 px wide and wider it has three columns:

- **Menu** (the rail at the left edge): the AgentOS mark,
  **New session**, **Sessions** and one item for every page: **Home**,
  **Inbox** (with a badge counting approvals, trades, agent questions and
  runtime issues), **Task Manager**, **GitHub**, **Scheduled jobs**, **Usage**,
  **Trading** and **Timeline**; at the foot **Search**, **Settings** and the
  status menu (connection state, theme, keyboard shortcuts, Settings). An
  item's name appears beside it on hover and on keyboard focus. One item is
  marked in the accent colour: the page you are on. In a chat, on New session
  and on the Sessions page that is **Sessions**. In a low window the items stand closer
  together, in a lower one the mark is left out, and when they still do not fit, the
  pages scroll between New session and Search.
- **List pane**: the Sessions list. **Sessions** in the menu, or Ctrl+B (⌘B on
  macOS), hides and shows it. **View all** at its head opens the Sessions page.
  Drag its edge (or focus the edge and use the arrow keys) to resize it; the
  width is remembered by the browser. In a narrow window the pane is drawn
  narrower, down to 240 px, so the page keeps 440 px. A fresh load always starts
  with the pane open. Settings has its own section list, so the pane steps aside while a
  Settings page is open (**Sessions** still reopens it) and comes back when you
  leave.
- **Main area**: the current route.

The Sessions list shows every session from `sessions.list`, grouped **By date**
(Pinned, Today, Yesterday, Previous 7 days, Older). Each row is a link, so a middle-click or
Ctrl/⌘-click opens the session in a new tab. A row shows the session's title
(its name, else its derived title; an unnamed session reads "New conversation"
with its short id beside the agent) on a line of its own, its channel as an icon,
and below the title its agent and when it was last updated, plus a running indicator while a task is queued or
running. The filter box matches titles, keys, agents and channels (and a
subagent's label), so typing `telegram` lists the Telegram sessions; the button
beside it, **Filter by agent**, narrows the list to one agent and then shows that
agent's face. **Clear filters** resets both. A row's ⋯ menu
(also right-click, or Shift+F10 on a focused row) holds Open in new tab, Rename,
Pin/Unpin (and Move up/down for pinned rows, which can also be dragged), Reset and Delete (both confirmed first), Export as Markdown and Copy
session key. The list refreshes on `sessions.changed` and every 5 seconds while the
tab is visible. Pins are stored on the gateway (`sessions.pin`), so the desktop
app, `agentos sessions pin` and the agent's `session_pin` tool share one Pinned
section; a session pinned elsewhere appears after the ones arranged here. The
order of the Pinned section and the grouping choice are stored in the browser.

**Child sessions (subagents) sit under the session that spawned them.** The
parent has a chevron, and while it is closed a count of everything under it,
with a dot when one of them is queued or running (read out as "a child session
is running"). Opened, each child is a row one step in, and its own children a
step further, in the order they were spawned: the order the
[Session tab](#session-tab) lists them in (top-level rows stay newest first).
A subagent's row shows its avatar with its status badge (the same avatar and
badge as in the Session tab, drawn from the child's session key), the label
the Session tab names it by (the session name, else the first line of its
task) instead of the key, and its state in words beside the agent: Queued,
Running, Done, Failed or Cancelled. The whole label is in the row's tooltip,
and it is the name the row's menu, its dialogs and its Rename field use
(saving the field unchanged renames nothing). A row whose `sessions.list`
entry carries neither a name nor a task keeps the title it had.

| Closed: the count and the running dot | Opened: six subagents and one of theirs | A filter that matches a subagent |
| --- | --- | --- |
| ![A session row with a chevron and the count 7 with a dot](assets/session-tree/web-session-tree-collapsed-dark.png) | ![The subagents under their session, each with an avatar, a status badge, a label and its state](assets/session-tree/web-session-tree-expanded-dark.png) | ![The filter "guide" showing two matching subagents under their parent](assets/session-tree/web-session-tree-search-dark.png) |
| ![The same, light](assets/session-tree/web-session-tree-collapsed-light.png) | ![The same, light](assets/session-tree/web-session-tree-expanded-light.png) | ![The same, light](assets/session-tree/web-session-tree-search-light.png) |

- **Closed until opened.** Opening the session of a child, from the Session
  tab's row, a transcript card's **Open session**, a link or a reload, opens
  its parents in the list. They can be closed again by hand and stay closed
  until another session under them is opened: going from one child straight
  to its sibling opens the parent again. What is open is not stored: a fresh
  load starts closed, apart from the open session's parents.
- **Filters keep the tree.** A child that matches the filter box or the
  agent filter stays under its parent, which is kept
  to carry it even when it does not match itself, and opened; children that
  do not match are left out, and the count is of what is shown. A parent
  closed by hand under a filter is closed for that filter: change the filter
  and it opens for the new matches.
- **Counts are of loaded rows.** The list holds the newest 500 sessions, so a
  parent's count can be lower than the number of subagents its Session tab
  lists.
- **What stays top-level.** A session without a parent link is an ordinary
  row, as before. A child whose parent is not among the loaded sessions (or
  was deleted) is a top-level row too, and still shows its avatar, its label
  and its state. Sections and pins place a family by its
  top-level session.
- The avatar and badge are loaded the first time a subagent's row is drawn,
  as a rule when a parent is opened (the row shows the channel tile for that
  moment), so the console's first load does not carry the avatar generator.
  The nesting rule is one module shared with the desktop app
  (`frontend/src/lib/session-tree.ts`).

Picking an agent under **Filter by agent** filters the Sessions list to it and makes it the
default for New session. **All agents** or **Clear filters** ends both, and so does deleting
the agent. With a single agent there is no such button; Settings › Agents manages agents.

Below 768 px a bar at the bottom takes the place of the menu and the pane:
**Sessions**, **Home**, **New session**, **Inbox** (with its badge) and
**More**. It is part of the layout, so it covers nothing of the page.

- **Sessions** opens the list as a page above the bar; so does a rightward swipe
  from the left edge. **More** has the AgentOS mark beside its title and opens
  **Search**, the pages the bar does not hold (**Sessions** there is the Sessions page,
  with the number of sessions and a live dot while one runs), **Settings** and the status
  menu.
- The same item again, `Escape` and the browser's Back close such a page.
  Choosing a session or a page closes it too and leaves nothing behind in the
  history: Back then goes to where you were before. Choosing a theme
  keeps More open, and choosing an agent to filter by keeps Sessions open.
- While the on-screen keyboard is open the bar steps aside, so the composer sits
  right above the keyboard. The console takes the keyboard for open while a text
  field has the focus and at least 120 px of the window are covered or, on a
  touch screen, gone. A window made lower with the mouse keeps its bar.
- Home, New session and Settings greet or list rather than say their name, so on
  a phone the shell writes it above them.

A pending approval from a session other than the one on screen appears in the
approval tray at the bottom right of every page. It can collapse to a count but
stays until every request is resolved. It starts collapsed on phones and on
chat pages (the open session has its own requests on the composer's panel, and
the expanded tray would cover the newest lines); once you expand or collapse
it, that choice holds as you move between pages. In a window at least 1440 px
wide the expanded tray stands beside the page, which gets narrower to make
room; in a smaller window it floats over the page's lower right corner.

A coding agent's question (a harness asking in the middle of its turn, see
[ACP harnesses](acp-agents.md#permission-modes)) comes through the same card,
in the tray, the chat and the Inbox, as a short form: pick or
type the answers and choose **Send answer**, or **Decline**. A browser step
shows its link and **Continue**.

### Routes

All routes live under the console base path (`/control` by default) and work as
deep links, through reload and browser history.

| Route | Shows |
| --- | --- |
| `/` | Redirects to `/chat` on every screen size. |
| `/chat` | The last active session, or the default webchat session. |
| `/chat/<agent>/<rest of key>` | One session. |
| `/new` | New session. |
| `/home` | Home: what needs you, the runtime's health and its activity. |
| `/sessions` | Sessions: search, filter and manage every session. |
| `/tasks` | Task Manager: running and recent agent work, with Stop. |
| `/usage` | Usage. |
| `/trading` | Trading (read-only, except on a paired browser). |
| `/automations` | Scheduled jobs (cron). |
| `/github` | GitHub: tickets, decisions and the state of the source; `?ticket=<id>` opens one, `?review=<id>` its change of the code. |
| `/inbox` | Inbox. |
| `/timeline` | Timeline: what happened, in order; `?session=<key>` for one session. |
| `/settings` | Settings. |
| `/settings/<section>` | One Settings section. |
| `/mcp/oauth/callback` | Finishes MCP OAuth, then shows Settings › MCP. |

A session key `agent:<agent>:<part>:<part>…` maps to
`/chat/<agent>/<part>/<part>…`, with each part percent-encoded. Any other key,
or one whose agent part is not a normalized agent id, maps to
`/chat/~/<whole key, encoded>`.

An unknown path shows a not-found page that names the path as plain text and
links to Home and Chat.

### Legacy URLs

Links from the previous console redirect (replacing the history entry, so Back
skips them) and keep the query parameters that still apply:

| Old URL | New URL |
| --- | --- |
| `/overview` | `/home` |
| `/cron` | `/automations` |
| `/chat?session=<key>` | `/chat/<agent>/<rest of key>` |
| `/chat?agent=<agent>` | `/chat/<agent>/webchat/default` |
| `/health` | `/settings/health` |
| `/channels` | `/settings/channels` |
| `/channels?view=setup` | `/settings/channels?setup=1` |
| `/mcp` | `/settings/mcp` |
| `/skills` | `/settings/skills` |
| `/memory` | `/settings/memory` |
| `/agents` | `/settings/agents` |
| `/env` | `/settings/environment` |
| `/logs` | `/settings/logs` |
| `/approvals` | `/settings/approvals` |
| `/config` | `/settings/advanced` |
| `/setup` | `/settings/setup` |
| `/settings?step=channels` | `/settings/channels?setup=1` |
| `/settings?step=<step>` | `/settings/setup?step=<step>` |

## Main Areas

Chat is the center of the console; everything else is a page in the
[menu](#layout-and-routes) or a section of [Settings](#settings).

| Page | Route | Use it for |
| --- | --- | --- |
| Chat | `/chat/…` | Run and resume sessions, follow tool activity, read artifacts and cards, compact. |
| Home | `/home` | Under a greeting and one status pill, three regions. **Needs you** lists up to five items (three on a phone) from the Inbox, each a link to where it is dealt with: first what waits on you (approvals, trades, setup and pairing requests, questions, requested changes that wait for your setup, GitHub tickets that need you, runtime errors), then what is only to review (finished children, failed or held-back scheduled runs, warnings), then **Open Inbox** with the total. It reads "All clear" only while the page is connected, the doctor report and every list the Inbox is made of (approvals, questions, finished work and scheduled runs, trades, setup and pairing requests, MCP sign-ins, GitHub tickets and what holds changes for them) have been read on that connection, the report has nothing to fix and nothing waits. A list the gateway does not offer, or trading being off, counts as read, and so do GitHub tickets when the gateway takes the connection for an agent’s. A gateway that is stopping, or too busy to answer, does not. Otherwise it says that it is checking, is not connected, or cannot confirm because a read failed; approvals and questions known to wait that could not be loaded are counted. **Refresh**, beside Health, reads all of them again. **Health**: readiness (checks passing as a ring; when not ready, the findings that Needs you does not already show, each leading to Health), provider and route, uptime and version. **Activity**: sessions (how many run, how many are stored, by channel, and when they were last active over the past day), a countdown to the next scheduled job run, usage (today's tokens and spend, plus how many sessions were active today) with a chart of tokens per session, and last a live event feed. Each figure loads on its own and links to its detail. |
| Sessions | `/sessions` | Every session in one list: a summary line (the total, an open/completed/failed/aborted breakdown and how many are executing now), search and filter menus for agent and status, a lifecycle chip per row, inline rename, a row menu with Open chat and Open in new tab, bulk delete, a new-session dialog that can create an agent, orphan flags. |
| Task Manager | `/tasks` | Every turn, subagent, coding agent and scheduled run that is waiting or running in any session, what it is doing (the tool it is in, or a coding agent's step kind), how long it has run, its session's tokens and cost, the session that started it, and Stop; then what just finished. See [Task Manager](#task-manager). |
| Usage | `/usage` | Spend in a range as the lead figure, with sessions, the average and the token mix (input, output, cache read, cache write) as one stacked bar; spend by day for a dated range; the top sessions charted beside spend by model (a ring and a ranked list); spend by agent; the sessions table; CSV export. The sessions table fits its card: a narrower one drops the cache columns, a phone-width one shows each session as a card of labelled values. |
| Trading | `/trading` | The trading engine's wallets, read-only: an overview (total value, 24h change, unrealized and realized PnL, gas, the allocation across tokens and each wallet with its networks), holdings with a price chart, orders, automations, the ledger history with PnL, the markets a token trades in, and liquidity positions as a list. **Automations** lists the DCA plans, price triggers and brackets of the shown wallets, grouped as needing approval, running, paused and finished (with a filter): a plan's next buy, budget, buys and average price; a trigger's or bracket's price lines, how far the price is from them and what it would move or moved; and the history of runs with the engine's reason and the transaction. A **Hide amounts** switch masks balances, values and PnL (prices stay visible) and is remembered in this browser. It says why nothing shows when trading is off, no vault exists, the vault is locked or there is no wallet, and where to change that. For most connections it has no fund-moving or state-changing actions: swaps, sends, approvals, order changes and every wallet or vault action stay in the desktop app and the CLI. On a **paired browser** (a gateway with `[auth.devices] mode = "required"`, see [remote access](remote-access.md#signed-requests)) it adds these: **Approve** and **Reject** on an order, recurring buy, trigger or bracket that waits for you, an **Unlock** form on the locked-vault screen, **Lock vault**, a **Trade** view with four tickets (Swap, Send, Bridge, Automate), controls on recurring buys, triggers and brackets, an **Allowances** view, hiding or showing a token in Holdings, actions on liquidity positions, and a **Wallets** view. Approve and Unlock open the signing sheet and ask the passkey (an approval after its terms were read back from the gateway and shown; the vault password is sent beside the signature, never inside it); Reject and Lock need no signature. **Swap** sells a token one wallet holds for another on the same network: pick what to sell and how much (**Max** keeps back gas when it is the network's own coin), search the token to buy by symbol, name or address (its full address is shown, and a token off the verified list is flagged), optionally type a slippage limit, and read the live price (estimate, the least you receive, rate, price impact, network fee, route), which refreshes every 15 seconds. The swap carries the figures you saw, so the gateway refuses it if the price got worse (the form says so and prices it again), and it is signed with the passkey: the sheet shows the request by token address and smallest unit, exactly as sent. A swap the daily cap would block is not offered. **Send** moves one token from one wallet to up to 20 addresses, each with its amount: an address must be a full `0x` address (names are not resolved), one of your own wallets is named, and the total may not pass the balance. The form stops, before anything is signed, on the zero address, on the wallet you are sending from, and on an address listed twice (the gateway refuses all three); an address that is the token's own contract is warned about and still sent if you go on. The signing sheet lists every address whole. **Bridge** moves ETH or the USD stablecoin (USDC on Base, USDG on Robinhood Chain) to the other network, into the same wallet, with a live price (estimate, least that arrives, fees, time, route); the request names what leaves and the least that may arrive (the figures of the price on screen, which the signing sheet shows), and the gateway refuses the bridge if it can no longer keep to them when it sends (the form says so and prices it again). **Allowances** lists what the shown wallets let other contracts spend (unlimited ones marked, with what is at risk) and **Revoke** sets one to zero. In **Holdings**, a row's hide button takes a token out of the portfolio and **Show hidden tokens** lists the hidden ones with a way back. Send, Bridge, Revoke and hide/show are each signed with the passkey. **Automate** sets up a standing order, which starts at once with no second approval: a recurring buy (token, dollars per buy, how often, and an end: a total cap, a number of buys, or both; optionally only below a price), a price trigger (sell part of a position, buy a token for a dollar amount, or only notify, when the price falls to, rises to, or for a sell trails from its peak by a percentage), or a bracket on a position (a take-profit line and a stop that is either a price or trailing, and the share to sell). A price is typed in dollars or as a move from the price now (`-10%`, `+15%`). Each of these that trades also has what it pays with or sells for: one of the wallet's own holdings on that network (its coin, or a verified token), starting on the network's USD stable, with its address shown; the request names that address, so the signing sheet does too. Left on "Not chosen", the request names none and the gateway uses the network's USDC (and refuses on a network that has none). In **Automations**, where the page goes once one is set up, a running or paused standing order has **Pause** or **Resume**, **Buy now** (recurring buy) or **Fire now** (a trigger; a bracket has one button per leg), and **Stop**, which asks first; a recurring buy also has **Edit** for the dollars per buy, the total cap and the interval, and sends only what changed. Pause and Stop need no signature; setting up, resuming, acting now and editing are signed with the passkey. In **Liquidity**, a Uniswap v4 position has **Collect fees** (when it has fees), **Remove** (the whole position) and, when one of your wallets owns it and it is not closed, **Add** (a deposit in dollars, into the same pool and range); a **New position** form opens one from a token found by search, optionally the token it is paired with and a fee tier (left open, the token's deepest pool is used), a deposit in dollars, and a range (a percentage either side of the price, only above it, only below it, or the full range). The form shows the pool it found: its pair and fee tier, what is in it, the paired token's address, the whole pool ID, and a warning when the pool runs a hook. The request names that pool and that paired token, so the signing sheet does too, and the gateway deposits into that pool or refuses; until a pool is shown nothing can be sent. Positions on other protocols are listed only. Each of these is signed with the passkey and only creates an order: the page moves to Orders, and nothing is sent until you approve that order there (a second signature). **Wallets** lists the vault's wallets with their whole addresses and does what the desktop's wallet sheet does: **Rename**, **Make primary**, **Export** (a keystore, or the private key itself, after the vault password; what comes back is shown in a read-only box with **Copy** and **Hide**, is taken off the screen after two minutes or when you leave the page, and is not kept once hidden; **Copy** puts it on the clipboard, which other apps can read and which Apple devices on the same account share), **Remove** for the ticked wallets (they are listed by address and the vault password is asked; at most 20 in one removal, since the signing sheet names each one whole, and their recurring buys, triggers and brackets end with them), **Create wallets** (one, or up to 30 at once; a batch's keys and recovery phrases can be shown for 15 minutes, each time with the vault password, until you press **Hide** or **Not now**, reload or open another page; once shown they too leave the screen after two minutes or when the tab is out of sight), **Import wallets** (private keys one per line, up to 100, or a keystore file with its password; a batch reports by line number what it took), **Change the password**, and the **Unlock mode** (automatic or manual). Where no vault exists the page offers **Create the vault** (a password of at least 8 characters, typed twice; with no unlock mode chosen the gateway's own `[trading] unlock_mode` applies, which is automatic unless set to manual, and the signing sheet says so), and where the vault is empty it offers Create and Import. Each of these is signed with the passkey. A password or a key typed in these forms is sent beside the signature, never inside it, is cleared from the form as it is sent, and is not written to the browser's storage. Closing the sheet sends nothing. |
| Scheduled jobs | `/automations` | What runs next and the next 24 hours as lanes, then scheduled jobs and their run health; create (blank or from a template), edit, run now, pause, delete, run history. |
| GitHub | `/github` | Mentions an agent answers on GitHub: what needs you, whether GitHub is being read and why not, the tickets by stage with their comments, what was decided on each comment and why, and Stop. See [GitHub work](github-work.md). |
| Inbox | `/inbox` | Everything waiting on you, grouped into approvals, trades, agent questions, GitHub tickets and runtime issues, answered here or, for a ticket, on the GitHub page. |
| Timeline | `/timeline` | What happened, the latest first, by day: turns started and ended, scheduled runs, errors, subagents and pending approvals across sessions; for one session (`?session=<key>`) also its tool calls and compactions. Filter by kind, load older events, live. See [Activity timeline](#activity-timeline). |

**Home** shows today's tokens and spend (since local midnight) from the
gateway's per-call usage records (`usage.daily`, see
[Usage and Cost](usage-and-cost.md#usage-per-day)), and says how many sessions
were active today. When the records began part way through today it says
since when, and when calls made today could not be recorded it says that the
figures are too low. Before the first record (right after an upgrade), and on a gateway
without the records, it shows the all-time per-session totals instead and is
titled "Usage, all time".

**Usage** lists the sessions active in the chosen range (All time, the last 7,
14 or 30 days) with their lifetime totals, charts the top 20 of them by tokens
or cost, rolls usage up by model, and exports the rows in range as CSV. For a
dated range the lead figure, the token mix and the model rollup count only the
usage inside the range, summed from the per-call records per local day, and a
spend-by-day chart shows each day. Usage from before the first record has no
time of its own: those days are drawn as "Not recorded" and a note says when
the records start. A later day whose calls could not be recorded is drawn the
same way; a day without calls shows $0. A day with only some of its calls
recorded is striped and marked "Incomplete", and a note says on how many days
calls were lost, because the range's figures are then too low. Before any record exists, and for All time, the page uses
the sessions' lifetime totals. The page leads with the spend in range and
where its cost comes from; the model rollup shows each model's share of spend
as a ring and a ranked list. A **By agent** panel splits the same spend per
agent (share of spend, tokens, sessions, cost; sortable by any column), from
the per-call records for a dated range and from the sessions in range for All
time; usage recorded with no agent id is listed as "Unattributed", and each
agent links to the Sessions page filtered to it (`/sessions?agent=<id>`). The
CSV export has an `agent` column. The page refreshes when a session changes,
at most every 5 seconds, with the 60 second poll as a fallback; see
[Usage per agent](usage-and-cost.md#usage-per-agent).

**Sessions** and **Home** load the newest 500 sessions. With more
than that, they say so ("Showing the newest 500 of N"); counts, search and
filters on the page cover only those.

## Gateway connection

### Connect screen

When the gateway requires a token (`auth.mode = "token"`) and this browser tab
has none, or the gateway refuses the tab's token, the console shows a
full-page **Connect** screen instead of the workspace. Nothing behind it is
rendered or requested. It takes the gateway token and, when the console should
reach a different gateway, its WebSocket URL; it shows the gateway's address
and where the token comes from (`auth.token`, or `AGENTOS_GATEWAY_TOKEN`).

A paired browser remembers only its scoped passkey token across tabs on
the gateway's HTTPS origin. Control access still needs the matching session
cookie or a fresh passkey sign-in. Passkey sessions can sign out and cannot
revoke devices. The gateway token stays in the current tab.

- A rejected token keeps the screen up with "The gateway rejected this token."
  and keeps the URL you entered.
- Too many failed sign-ins (`AUTH_RATE_LIMITED`) disable the form and say that
  sign-in is rate limited. The console does not retry by itself.
- If the gateway does not answer within 10 seconds, the screen says it could
  not be reached; a connection that is refused outright says so at once. The form stays usable during an attempt: correct the address
  and connect again at any time.
- A new address is saved for this browser only after that gateway connects, so
  a mistyped or unreachable one does not stick across reloads.

**Settings › Gateway** changes the same connection from inside the console. The
token is required only when the gateway uses token auth (`auth.mode =
"token"`); otherwise the WebSocket URL can be changed on its own. **Disconnect**
closes the connection and stops reconnecting until you press **Reconnect** or
reload the page. After a switch the section shows the new address and
"Connected to <host>." once that gateway answers.

Connected to a gateway other than the one that served the page, the console
reaches it only over its WebSocket: the page's security policy allows HTTP to
its own origin only, and the tab's token is never sent to any other address.
Approvals (the inbox, the tray and the approval mode) work over the socket.
The permission mode control, uploads of files over 2 MB and cards whose
data loads over HTTP are not available there and say so. Open the console
from that gateway's own address to use them.

### Credentials in a link

A link may carry the token once, as `?token=…` or `#token=…`, for example
`http://127.0.0.1:18791/control/chat#token=abc`. Before anything else runs,
the console stores it for this tab only (`sessionStorage`, key
`agentos.wsToken`) and replaces the URL, so the address bar and Back never show
it. A new tab starts without a token, except one opened with a session's
**Open in new tab**, which copies this tab's sign-in.

A `gatewayUrl` parameter is never applied silently: a dialog shows the full
address and what will be sent first, and the URL is only used after you
confirm, and only in a top-level window (never inside a frame). Your current
token is never sent to that gateway: it is used only if the same link carries a
`token` (held with the address and used only for that gateway; **Stay here**
discards it), otherwise the Connect screen asks for one. The address is saved
for this browser only after that gateway connects; until then a reload returns
to the previous gateway. The switch replaces this tab's stored token, so the
previous gateway's token must be entered again to switch back.

**Settings → Gateway** shows limited mode when connected to a different
address. The console version describes the page you loaded. The new
gateway decides whether you need a token when you connect. Open its own
console for auth details, artifact previews, MCP sign-in, elevated mode
and uploads over 2 MB.

### Short drops and restarts

A connection loss shorter than 2 seconds changes nothing on screen: the status
stays as it was and no control is disabled. After that, the status changes and
disabled controls say why. A message sent while the socket is reconnecting is
delivered once when it is back, or shown as not sent with **Retry**; it is
never lost silently.

When the gateway announces an in-place restart (`shutdown` with
`restart_expected_ms`, for example after **Restart gateway** in Settings), the
console shows **Restarting gateway…** instead of an error, reconnects on the
gateway's timing, and refreshes the open view once the hello succeeds. Cached
data (agents, sessions, the update notice) is refreshed after every
reconnect, and dropped when the console connects to a different gateway.

If an open tab's console is older than an upgraded gateway
(`PROTOCOL_MISMATCH`), the console says a newer console is available and offers
**Reload**. It may reload by itself, but at most once per console version
within 60 seconds, so it can never loop.

## Runtime status (truth badge)

The status button at the foot of the rail (on a phone, a row in **More**) answers
"is what I am seeing true and fresh". It shows one of six states and how fresh the view is:

| State | Meaning |
| --- | --- |
| Ready | Connected, frames are arriving, and the doctor reports no error-level finding. |
| Degraded | Connected, but a doctor finding is at error level, `/ready` reports `safe_mode` or `draining`, or no frame has arrived for 2.5 tick intervals (the view is a snapshot). |
| Connecting | The WebSocket is opening, `/ready` reports `starting`, or the gateway announced an in-place restart (`shutdown` with `restart_expected_ms`) and is on its way back. |
| Blocked | The gateway refused the handshake, read from its typed error: bad credentials (`UNAUTHORIZED`), too many failed sign-ins (`AUTH_RATE_LIMITED`), or a different protocol version (`PROTOCOL_MISMATCH`; when the console is the older side, reloading the page fixes it). The console does not retry these by itself. |
| Offline | No connection. What is on screen is the last snapshot. |
| Unknown | Connected, but the doctor report has not arrived or could not be loaded, so "Ready" cannot be claimed. |

Next to the state is the source and its age: `Live · 12 s` (age of the last
frame the gateway sent), `Snapshot · 3 min` (the connection dropped; data is
from before), or `Unavailable` (never connected). Open the status menu for the
reason and exactly one recovery action: **Retry connection** (reconnects at
once, skipping the backoff, and opens a new socket when the current one still
looks open but has gone silent), **Open attention inbox**, or **Open
Health**. A connection with no frame for 2.5 tick intervals is dropped and
reopened by itself.

The badge refreshes from the connection itself: the hello, every event frame,
the gateway's `tick` (every 30 s), and a shallow `doctor.status` plus
`GET /ready` (its `state`: starting, ready, draining, safe_mode, and the
`failing` checks) read on connect and every fourth tick (a `health` event or
a `state_version` revision triggers an extra read, once the gateway sends
them). It runs no polling timer of its own; a one-second display clock only
ages the "Live · 12 s" readout. Screen readers hear the state when it
changes, not the ageing freshness.

## Task Manager

**Task Manager** (`/tasks`) lists the work
that is waiting or running in every session, oldest first, then the 50 tasks
that ended last, the latest first (`tasks.active`). A row shows the session's
name, its kind (Chat, Channel, Subagent, Coding agent, Scheduled), its status
with the shared status glyph, the agent, when it was queued or started, how
long it has run (ticking while it runs, on the gateway's clock), its session's
tokens and cost, and a link to the session that started it. A message taken
back before it ran says "Never started". While a turn is in a tool the row
names the tool (its identifier, such as `exec_command`) and how long it has
been in it. A coding agent's row says only what kind of step its harness is on
("Running a command · 3 steps"): never the step's label, which can name a
command or a file. **Running now** above the list counts what is running and
waiting and adds up the tokens and cost of the sessions with work running; a
session's totals move when one of its turns ends, not token by token.

The live rows are read again when work is queued, starts, ends or enters or
leaves a tool (`tasks.changed`, which carries no session, task, agent or tool
name), and when a session changes, while the page is on screen; the finished
rows only when something finished.

**Stop** asks first and calls the same methods as the chat's Stop. For a turn
it calls `sessions.abort` with the task's id: a waiting message is only taken
out of the queue, and a running turn stops with every running subagent and
coding agent under its session, as the confirmation says. For a coding agent
it calls `acp.cancel`, which stops the harness's turn and drops its waiting
messages. If the run had already ended, the page says so (also when a
waiting message was taken into the running turn just before). A waiting
message that starts while the confirmation is open is stopped as a running
turn, with everything under its session. Finished rows have no Stop. The page is the operator's: a connection the gateway recognizes as an
agent's is refused the list. On a loopback gateway that includes a browser
that connected while an agent's shell was running; the page says to reload once
the shell has finished.

Not covered: heartbeats and memory reviews (they run outside the task
runtime, so they are not listed), background shell processes a tool started
(they are not tasks), CPU and memory use, approval history, a team grouped as
one unit (its members are separate Subagent rows linked by "From …"), the
desktop app (web console only), and history beyond the latest finished tasks
(no paging).

## Attention inbox

**Inbox** (`/inbox`, `g i`, or **Inbox** in the menu) lists everything that
waits on you. The menu item carries a badge with the count, and a new item is
announced to screen readers:

- **Approvals** of every namespace (the same queue as Settings › Approvals and
  the approval tray).
  The same command waiting in several sessions is one item, "Seen in N
  sessions", and each occurrence keeps its own **Approve once** / **Deny**
  and a link into its session. Each card names the requesting agent and has
  a **Copy command** button. A push notification for an approval opens
  `/inbox?approval=<id>`, which scrolls to that approval and focuses it.
- **Agent questions** (`ask_user`): the option chips and a free-text reply,
  sent as your next message in that session (to every session, when the
  same question was asked in several). On every connect the console asks
  the gateway for the questions its 100 most recently updated sessions end on
  (`sessions.questions`), so the inbox and its badge list them after a reload
  without opening each session; after that new questions arrive live. A
  question whose session was deleted disappears.
- **Trading**: everything the trading engine holds until you approve it (orders,
  liquidity changes, DCA plans, price triggers, brackets), whoever asked, with
  the same card as in the chat and **Open session**. A multisend is one item:
  one decision covers every transfer.
- **Channel access**: people who messaged a Telegram channel, or a Discord,
  Slack or MS Teams channel with `pairing_enabled`, and are waiting to be let
  in (`channels.pairing.list`), oldest first. Each row shows the sender's
  handle or name (as plain text), the channel, the sender id and when the
  request expires, with **Approve** (`channels.pairing.approve`) and **Deny**
  (`channels.pairing.deny`). Deny asks for confirmation first: the sender has
  to write again to get a new request. The same requests are listed in
  Settings › Channels.
- **GitHub**: tickets of [GitHub work](github-work.md) that need you, one entry
  each: first those with a change of the code to review, then the longest wait. A
  row names the thread and its title and says why it waits, in the words of the
  [GitHub page](#github). It is a link: to the change when one is ready ("Change
  ready for review", `/github?review=<ticketId>`), else to the ticket
  (`/github?ticket=<id>`). One whose run, change or reply failed has the cross of a
  failure in place of the raised hand. The title is text from GitHub, shown as plain text with a
  mark for characters that show nothing or turn the text around. Before them, one
  entry says that requested changes wait for your setup, whatever their number, with
  the reason (see [Changing code](github-work.md#when-no-change-is-made)). It leads to
  the GitHub page.
- **Finished work**: subagent and coding-agent runs that ended (done or
  failed) in the last 7 days and that you have not read, newest first, each
  with the start of its last reply (shown as plain text: it is the agent's
  own), **Open session**, **Open parent** and **Mark read**.
- **Scheduled runs**: cron runs that failed, or that were held back for a
  used-up subscription window ("Held back: quota"), with the error or the
  summary, **Open job** and **Mark read**. **Open job** goes to
  `/automations?job=<id>`, which marks that job in the list and opens its run
  history; a job that no longer exists is reported in a toast and the page
  shows as usual.
- **Runtime issues**, typed from `doctor.status` findings and the connection
  state: `gateway_unreachable`, `auth_failed`, `protocol_mismatch`,
  `model_auth_required`, `rate_limited`, `channel_terminal`, `safe_mode`,
  `update_failed` and `doctor_warning`, plus `mcp_auth` from `mcp.status`: an
  enabled OAuth MCP server that is not signed in ("Sign in to <name>"), with
  **Sign in** (`mcp.oauth.start`, which opens the provider's sign-in page and
  returns through `/mcp/oauth/callback`) and a link to Settings › MCP. It
  leaves the inbox once the server is signed in. `integrity` is the gateway's
  `trading.integrity.alert`: an order, a DCA plan, a price trigger or the list of
  [paired devices](remote-access.md#paired-devices) did not match its seal, and the
  gateway refused it. Each offers the actions that fit it:
  the doctor's fix steps in place (each command with a copy button), a jump
  to the right settings screen,
  **Retry connection**, and **Dismiss** (for this browser session only).
  While the console is offline only the connection issue and the integrity
  alerts are listed; the last doctor report is not repeated as if it were current.

An integrity alert says what failed and what to do, with **Open Trading** or, for
paired devices, **Open settings**. The gateway announces an order, plan or trigger
once and cannot be asked about it later, so that entry is kept in the browser, per
gateway and across reloads, until you **Dismiss** it. The one about paired devices
has no **Dismiss**: it leaves by itself once `devices.list` says the list is
verified, and only a connection that may not read the list can dismiss it. The same
alert again, as on a reconnect, does not add a second entry. A browser that was
connected as a paired device is cut off by that alert, and reads the reason on the
screen that asks it to pair.

Approvals come from the same store as Settings › Approvals, which the gateway
keeps current with `approval.requested` / `approval.resolved` events (one
backfill per connect), and the list updates when that store changes; the
inbox adds no timer and no polling of its own for them (**Re-check** asks for one
backfill). Trading requests are read from the engine on every connect, when it
reports a change, and once a minute. Items show when they started waiting ("since
11:32"). An empty inbox says "All caught up" only while the console is
connected.

The inbox groups items by kind, with a count in each group's header. Each item
is a compact row (its title, a one-line preview and when it started waiting)
that opens in place to the decision; the first row of each group, and the
approval a notification points at, start open. A resolved item fades out.

Finished work and scheduled runs come from the gateway's inbox
(`activity.inbox`, read on every connect and again when the gateway sends
`activity.changed`). **Mark read** and **Mark all read** clear them for every
browser and device connected to the gateway (`activity.mark_read`); the read
marks are kept in the gateway's database. Approvals and questions cannot be
marked read: they leave when they are answered. The Inbox badge counts all of
them.

Pairing requests are read on every connect and again when the gateway sends
`activity.changed` with the reason `pairing`, which it does when a request
arrives and when one is approved or denied through the gateway (the console,
Settings, another connected client). A request answered with
`agentos channels pairing` from a separate process shows as answered on the
next connect or **Re-check**. MCP servers waiting for a sign-in are read
from `mcp.status` on every connect and each time the doctor report is re-read
(every two minutes); **Re-check** reads both at once. Neither adds a timer.

GitHub tickets are read from `work.tickets` on every connect and again when the
gateway sends `work.changed` about tickets or changes, so an entry leaves once its
ticket no longer waits. There is no timer. The gateway answers with at most 100
tickets at a time, the ones opened last; when it has more, every count they are
part of says "at least" or ends in "+", and the GitHub page has the rest. The
desktop app lists the same tickets in [its own way](desktop-app.md#tickets-that-need-you).

Each row carries one of five state glyphs that the session list uses too:
**working** (a breathing dot), **needs you** (a raised hand), **done** (a
check), **failed** (a cross) and **idle** (a dashed ring). In the session
list, a session with a pending approval or question shows the "needs you"
hand before its title, and a running one the breathing dot on its tile.

### Setup requests

When an agent files a setup proposal (`propose_setup`, see
[`agents.md`](agents.md#set-up-agents-from-chat)) it appears in three places: as a
card in the chat that asked, at the point of the tool call; as a **Setup requests**
group in the Inbox, counted in its badge; and nowhere else. The cards
and the unlock dialog load on demand (the initial bundle carries only the connect
plumbing; the store the badge reads loads after the first paint). A gateway that predates `setup.proposals.*` does not list
them in its hello, and the console then shows nothing.

A card shows the agent's summary as plain text in a box labelled "Agent's words, not
verified", the gateway's risk notes in a warning box, the operations, the agents
(with avatars) and channels affected, the exact diff (before and after, signed
lines, raw JSON in a disclosure), the requester, a live countdown, and the
status. **Approve** sends the id and content hash, **Deny** an optional reason (which
presses they take is the same as for the [answers to an approval](#approvals)),
**Edit** opens Settings › Agents prefilled (agent creation only). Results:
applied (with **Restart now**, a safe restart, when one is needed), denied, failed
with the reason, expired, and out of date with **Ask the agent to propose again**.
Updates arrive as `setup.proposal.created` / `decided` events when the console has
proved it is you, and by polling `setup.proposals.list` every 20 s while the tab is
visible and on every reconnect.

![The Inbox's Setup requests group with a pending card](assets/setup-approvals/web-pending-list-dark.png)

![A setup request in the Inbox of a locked browser: the card says that this browser is locked and the request cannot be decided yet, with Unlock beside it, and its buttons are disabled](assets/setup-approvals/web-card-locked-unlock-prompt-dark.png)

![The Unlock this browser dialog: a command to copy for a link, and a field for the owner secret](assets/setup-approvals/web-unlock-dialog-dark.png)

**Unlock this browser.** The loopback console proves nothing by default, so it can
read proposals but not decide them, and Settings › Agents is read-only ("Unlock this
browser to edit agents"; so is creating an agent from the new-session dialog,
which says so too). Your answer to an agent's command approval needs no such unlock.
**One** dialog, **Unlock this browser**, unlocks all of it. These open it: **Unlock** in
Settings › Agents and Settings › Approvals, on a setup request and beside **Undo**, and
the button of the dialog's own name in [GitHub](#github). The dialog closes by itself once the gateway knows this browser is
yours, and the keyboard goes on where you opened it. Two ways in:

- Run `agentos console --unlock` in your own terminal and copy the link it prints
  into your browser (`--unlock` never opens a browser itself, and `--unlock --open` is
  refused: a browser's command line is readable by other processes). The link carries a **single-use nonce**, not the gateway's owner secret: the
  console redeems it over its own connection, the gateway treats that connection as
  you and hands the browser a session proof it remembers (see
  [Remembered browsers](#remembered-browsers)). The link works once and for two minutes; the
  address bar is cleaned at once, and the browser's history entry is
  harmless once the nonce is spent or expired. The nonce is only as private as your
  terminal output and address bar during those two minutes: the gateway refuses to
  redeem it for a connection it recognizes as an agent's, but not for an unbound
  process that could read it. `agentos console --lock-all` forgets every remembered
  browser. For a link that was used already, has expired or was opened in a console that is
  connected to another gateway, the dialog opens by itself on the page the link leads to,
  once, and says so.
- Or paste the gateway's owner secret (the file `wallets/operator.secret` in the
  state folder) into the dialog. Once the gateway accepts it, the console trades it for the
  same remembered proof and drops the secret, which changes at every gateway restart. The
  new proof takes the place of an older one, which the gateway then forgets; a secret that
  is refused changes nothing. If the trade fails, only this tab is unlocked, until it is
  closed or the gateway restarts. The same holds for a secret the gateway had not answered,
  because an agent ran a command, when you reloaded the tab or connected it to another
  gateway: it can unlock the tab later, but it is not traded then.

Both go only in the WebSocket handshake, and only to the gateway the console is served
from. Each handshake carries what the browser holds then, also when a tab connects again
by itself (the gateway's address is a loopback or `wss` URL on the page's own host and port; never one
you typed into Settings). While an agent runs a command the gateway will not trust
the connection ("An agent command is running"): try again when it finishes. A proof the
gateway no longer knows (forgotten, expired, or `--lock-all`) is refused: the browser is
locked again, and the dialog says that it was not accepted.

#### Remembered browsers

You unlock a browser **once**. The gateway keeps only a digest of the proof (in its
database, with when it was created and last used, and a name such as "Chrome on
Linux"), and the browser keeps the proof in `localStorage`, so closing the tab,
opening another one or restarting the gateway does not lock it again. It stays
unlocked until **30 days after its last use** (each connect slides that forward;
`[setup] console_remember_days` changes it, 1 to 90), and never longer than **90 days
after you unlocked it**: after that the browser asks to be unlocked again however often
it is used. At most 32 browsers are remembered; a new one replaces the least recently
used. **Settings › Approvals** lists every
remembered browser (this one marked, last used, remembered until) with a **Forget** for
each. `agentos console --lock-all` forgets all of them, and works while the gateway is
stopped too (it then deletes the stored proofs from the gateway's database). An agent's
connection can neither present, list nor forget them.

**The trade-off, plainly:** a remembered browser's storage can be read by any process
running as the same OS user, and while its proof is valid it has your standing
on this gateway: it can approve proposals, edit agents and routes, and undo changes. That
includes a detached process of your user that is not a descendant of an agent's exec: the
gateway recognizes an agent by its token, its process tree and its exec window, so a
process an agent left running after those end looks like you. Forget the browser on a
shared or untrusted account, and do not remember one you would not hand your
`operator.secret` to.

The console's own origin also serves downloads (artifacts, attachments, the legacy
`/api/v1/...` routes and download tickets). Audited: every one is sent as an
`attachment` with `Content-Security-Policy: default-src 'none'; sandbox` and
`X-Content-Type-Options: nosniff`, so a file an agent published cannot run as a page
next to the console and read its storage; the legacy session-key routes had no CSP or
`nosniff` before and now do. Nothing else on that origin serves agent-chosen content.

Settings › Approvals also holds **Setup requests from chat**, three cards for
`[setup] auto_apply`: **My own requests** (`operator`), **Everything I ask for**
(`all`) and **Always ask** (`never`), and how long a browser stays remembered. With `operator`, a change to an agent's own access, or one that
widens session access, still shows as a pending card with one click to approve.

![The Inbox after opening the single-use link: the cards can be decided](assets/setup-approvals/web-inbox-unlocked-by-link-dark.png)

![Opening the same link a second time: it was already used](assets/setup-approvals/web-unlock-link-used-dark.png)

**Applied at once.** When you ask an agent for a setup change in your own chat, in an
unlocked console, and the session has full access, the change is applied at once and the
chat shows an **Applied** card instead of an approval card: who asked and where, the
agent's one-line summary (still labelled as the agent's words), what changed (the exact
diff, one fold per entry), **Restart now** when a restart is needed, and **Undo**. Undo
puts the previous settings back; if something else changed them since, it says which
paths and does nothing. An undone card reads **Undone** and, for a team, says its
workspace folders stay on disk. Requests that are not yours still come as the approval
card above. See [`agents.md`](agents.md#set-up-agents-from-chat).

![An Applied card with Undo](assets/setup-approvals/web-card-applied-undo-dark.png)

![The same card after Undo](assets/setup-approvals/web-card-undone-dark.png)

![A change to the agent's own routes asked from an unlocked console: it still waits as a pending card, one click to approve (`auto_apply = "operator"`)](assets/setup-approvals/web-card-own-routes-pending-dark.png)

![The gateway's own notice after an automatic apply: the agent answered only "Done.", and the transcript still says what was applied and how to undo it](assets/setup-approvals/web-gateway-notice-dark.png)

![The same request arriving as a turn another turn queued (`sessions_send`) on your own session: the gateway files it as a pending proposal, and the agent says why it waits](assets/setup-approvals/web-card-queued-turn-pending-dark.png)

![Settings › Approvals after a gateway restart: the browser is still unlocked and listed as remembered, with Forget](assets/setup-approvals/web-remembered-browsers-dark.png)

Screenshots come from a scratch gateway (throwaway state, a scripted stand-in for the model
that calls the real `tool_search` and `propose_setup` tools).

**What the card also shows.** A request that only the console may decide
(`requiresConsole`: it widens session access or changes the requesting agent
itself) carries "Approve here: chat channels can't approve this". A decided card
names who decided it: "Approved by 4242 on tg" for a chat approver, "...with a
one-time code" for email. For email approvers the card has **Approve from email**:
**Get a code** mints a one-time code (`setup.proposals.code`), shown once with its
lifetime, tries and approver (a choice when the channel lists several), with a copy
button for the `/approve-setup` command. A field the agent filed that is not in the
exact changes (a `role` only seeds files) reads "not in the exact changes". A new
agent's block with tools, skills, workspace, model or `allow_*` settings stays
open while Approve is enabled. **Edit** is offered only for a request that is
exactly one `agent.create`, lists every field the form has no input for, and says
so if closing the request afterwards failed.

![A request only the console may decide](assets/setup-approvals/web-card-console-only-dark.png)

![A request approved from Telegram, in the chat that asked](assets/setup-approvals/web-card-approved-from-chat-dark.png)

![Get a code for an email approver](assets/setup-approvals/web-card-email-code-dark.png)

![A new team's diff: every agent block that sets a workspace stays open](assets/setup-approvals/web-card-team-sensitive-diff-open-dark.png)

## Activity timeline

**Timeline** (`/timeline`; the page is titled Activity timeline) lists what happened, the latest first, grouped by
day (`activity.timeline`). Across sessions it shows turns starting and ending,
scheduled runs, errors (a failed turn, with its exception class such as
`ProviderError`), subagent and coding-agent runs, and approvals waiting for
you; each event links to its session's own timeline, and an approval to the
Inbox. Approvals that wait for you come first, before every other event and
whatever their age, in both views. Heartbeat and memory runs are left out.

`/timeline?session=<key>` (a session's events link there) shows one session:
its turns, each tool call it made with whether it worked, failed, is still
running (only in the turn that runs now) or has no result recorded (its turn
ended or was cut off first), the subagents and coding agents it started (each
linking to its own timeline), its compactions (how many messages were
summarized and the tokens before and after) and its errors and pending
approvals. A message sent while a turn ran is part of that turn; a turn that
never started shows once, as queued or never started. **Open chat** opens the
session; **All sessions** goes back. A key typed by hand is read as the
gateway names it (`webchat:default` and `subagent:agent:…` resolved, the agent
id lower-cased and cut to 64 characters).

A tool call is named by the name the model called, and only when that name
is a plain identifier and a tool this gateway has registered
(`exec_command`): never its arguments, its result, a command, a path, a
message, an error message or a session or job name. Otherwise it reads "Tool
call", and a line above the list says why, once: the session is a coding
agent's (whose harness names its steps in free text) or one the gateway has
no record of, the name was not an identifier, or it is no tool this gateway
has.

The kind toggles above the list narrow it (kept in the URL as `?kinds=`);
turning the last one off shows them all, and the events stay on screen while
the new ones load. **Load older** reads the next page. When one source (a
long chat without tool calls, hours of heartbeats) has nothing of the chosen
kinds in the rows a page may read, the page still lists the other sources'
newer events and stops at the time of the last row it read, saying that
older rows had nothing to show. Times are on the gateway's clock.

Live: a session's timeline follows that session's stream and reads the first
page again when a turn, tool call, error, compaction or subagent changes it;
the timeline across sessions does so on `activity.changed`,
`approval.requested` / `approval.resolved`, `tasks.changed` and
`sessions.changed`. A burst of changes is read once, at most every 750 ms,
and a change during a read is read once that read ends. A change reads the
first page; when it does not reach the newest event already on screen (more
news than a page holds), the pages after it are read too, at most as many as
are loaded. Once the fresh pages reach that event, they go in front of the
loaded pages, and events above their oldest one that they no longer list (a
turn that changed, an approval that was answered) leave; the older pages
stay. If they still do not reach it, only the fresh pages stay and **Load
older** goes on from them. Either way the list is kept as pages of 100
events, so a change adds a page only for a page's worth of news; a reconnect
reads every page again (as many as the list on screen fills), and a change
reads on at most that many. The page also reads the first page again when
its tab is shown again (and not every loaded page on top of it). While the tab is hidden it holds no subscription. The page is
the operator's: a connection the gateway recognizes as an agent's is refused.

Not covered: approval history (answered approvals are not kept with their
time), scheduled runs that failed before a turn started (they are in the
Inbox), tool calls and compactions across sessions (open a session for them),
heartbeat and memory runs, and the desktop app (web console only). A tool
call's time is its turn's transcript row's, and the tool calls of one round
show as running until the whole round's results are written. Rows a
compaction keeps are written again with the compaction's time, so their tool
calls move to it; a compaction while you page can leave the older pages out
of order or short until the page reads again from the top. One session's
turns are listed in the order they were queued, which can differ slightly
from their times (a turn queued behind another starts later); a live change
can then leave out such a turn just below the fresh first page until the
page is read again from the top.

## GitHub

**GitHub** (`/github`) shows what an agent
does with mentions in a repository's issues and pull requests. Setting it up and
the rules are in [GitHub work](github-work.md); while it is off, the page shows
the steps and an example. The page cannot save the setup.

- **The source**: one line with the repository, the agent's account, the agent,
  the mode, the last read and the next one. It says "Reading" only when the
  gateway answered and reads GitHub about every 10 minutes or more often; else
  "Waiting to read" (GitHub asked for a pause, `poll_seconds` is over 10
  minutes, or a read is overdue), "Starting to read" or "Last known:". When it is
  held back or the last read failed, the page gives the reason in plain words,
  what to do about it and the setting, with the commands that approve and apply
  an edit of it.
- **Needs you**: tickets that wait for you, with why and the next step. While
  changes are held for a reason that you have to end, and a ticket waits for that,
  it says so first, once for all of them: why, what to do and the setting. Not so
  when you switched changes off. "Nothing
  needs you" is said only when the source line says "Reading" and the gateway
  answered that neither is the case; else it is "No ticket needs you".
- **Tickets**: all others: working, answered and stopped ones, newest first, with
  a filter (`?show=`). Each has its thread, who asked, its stage and its age, with
  links to the thread, the reply and the session of the latest run. Opening one
  (`?ticket=<id>`) lists its comments with what was decided and why; the page
  says so when the linked ticket is not in the lists shown. That, and that there
  are no tickets yet, is said only once every list was read. The keyboard follows
  a ticket that moves to another list, also while the command palette or another
  dialog is open: it is at the ticket when that closes.
- **Decisions**: every comment that was decided, the latest first. **Would
  accept** is marked "not run": nothing happened for that comment.
- **Stop ticket** says what it does to a ticket in its present stage and asks
  first. If no answer comes for ten seconds you can close the question; how it
  ended is still told. Later tickets in the thread start without its earlier
  comments and replies. A browser that has not proved it is yours cannot stop one: the page
  then offers the unlock dialog (see [Setup requests](#setup-requests)).

### Reviewing a change

An allowed person can ask for a change of the code in an issue once you have switched
that on: see [Changing code](github-work.md#changing-code). While changes are held, a
ticket with such a request names the reason, and what to do about it when it is opened.

A ticket with a change has **Review change**. While the change is ready, the entry of
its ticket on Home and in the [Inbox](#attention-inbox) leads to it as well. Both open
it full width at `/github?review=<ticketId>`. From top to bottom the page has:

1. **What approving does**: the repository, the branch it goes into, the branch it
   comes from, the commit, whether it opens a draft pull request or updates one,
   whether anything of it is public, and what you asked for if it is your own
   request. **Go to your decision**, beside the title, leads past the rest.
2. **Check**: how it ended, from the gateway's own record and not from what it
   printed, with the command and the output.
3. **Files**: a list (one tab stop, arrow keys inside) and the changed lines of
   each file. A line that wraps goes on further in, along a rule. A file with more
   than 400 changed lines starts closed. The gateway points out files that change
   what runs by itself, the rules agents follow, or that hold characters which do
   not show. If fewer or more lines came than the gateway counted, the file says so.
   The lines of a version that was discarded or replaced can be read for 30 days from
   then on. After that each file says that they can no longer be read; the rest of the
   page stays. A version that was approved once keeps its lines, as it may be public.
4. **Texts for GitHub**: the title and the text of the pull request, the answer in
   the issue and the commit message, word for word and as quotes. A pull request
   that is there keeps its title and text.
5. **Your decision**, last.

| The change | What you can do |
| --- | --- |
| Waits for you | **Approve and open draft pull request** (or **Approve and update pull request**), **Ask for changes**, **Discard**. Each asks once more. |
| Was replaced or changed while you read | **Show the new version**. The decisions are off until you did: the page never swaps what you are reading. |
| Is being published, is published or was discarded | Nothing; the page says where it stands, with the link to the pull request. |
| Its run left none, or the request that replaced it came to nothing | **Ask for changes**, once the ticket waits. |

An approval names the commit and the digest of the version on the page, so it can
never fit another one; the gateway refuses it then. The confirmation shows the
commit and the first 12 characters of the digest, which are the ones a signing
sheet begins with. An open confirmation belongs to the version it was opened for:
once that moved on, it can only be closed.

Before you confirm, it says so if the checks did not pass, also when they were
stopped for time, memory or disk (the button then says **Approve anyway**), which
files change what runs by itself, and how many files had no line in view. A double
click never confirms. If no answer comes for ten seconds you can leave: the page
shows where the change stands.

What you write in **Ask for changes** starts another run. The agent reads it and may
repeat it in what becomes public, so write nothing private there. Beside the
approval of such a version the page asks you to check for it; it does not look for
your words itself.

Reading needs no unlock; deciding does, as for **Stop ticket**. While changes are
held the page gives the reason and what to do about it, and only **Discard** works.
It says that nothing of a version is public only when that version was never
approved.

File names, lines, output and texts are shown as plain text, each drawn inside its
own line. A character that shows nothing or turns the text around gets a visible
mark, such as `U+202E`, once for a whole row of the same.

### Text and updates

Text from GitHub is shown as plain text, and a link is made only when it leads
to `https://github.com/`.

Live: the page follows `work.changed` and reads again only the parts it names
(the source, the tickets, the comments, a change), one read of a list at a time; a new
connection reads all of them. A read of GitHub that finds nothing sends no
event, so the state is read once more shortly after each read is due. **Show
older** joins the next rows on; new ones come in on top, and what is on screen
stays. While the tab is hidden the page follows no change and reads nothing of
its own accord; a new connection, or opening the page in a hidden tab, still
reads once.
The page is the operator's: a connection the gateway recognizes as an agent's is
refused.

## Keyboard Shortcuts

`Mod` is `⌘` on macOS and `Ctrl` elsewhere. Press `?` (or `Mod+/`) to open the
shortcut overview, which shows the keys for your platform.

### Command palette

`Mod+K`, or **Search** in the menu, opens the command palette. Type to
search, in labelled groups, across **Sessions** (titles and keys), **Pages**,
**Settings** sections and **Actions**: New session, Switch agent…, Toggle sidebar, Switch to
system / light / dark theme, Open keyboard shortcuts, Retry connection, Open Inbox, Compact current session, Export current session, Toggle workspace panel, and Open Files, Open Browser or Open Session in the workspace panel. An
action that cannot run right now is listed as disabled with its reason (for
example, Compact while a turn is running). Arrow keys move, `Enter` runs,
`Escape` closes and returns focus to where it was. If sessions cannot be
loaded, the Sessions group says "Couldn't search sessions. Try again." while
the other groups keep their matches.

### Global

| Keys | Action |
| --- | --- |
| `Mod+K` | Open the command palette |
| `Mod+B` | Toggle the sidebar (the list pane; on a phone the Sessions page above the bar) |
| `Mod+/` | Show keyboard shortcuts |
| `?` | Show keyboard shortcuts |
| `Mod+Shift+O` | New session |
| `Escape` | In chat: stop the running turn, or recover queued messages |

### Navigation chords

Press `g`, then a destination key within **1.5 seconds**:

| Keys | Goes to |
| --- | --- |
| `g c` | Chat |
| `g h` | Home |
| `g i` | Inbox |
| `g s` | Sessions |
| `g u` | Usage |
| `g r` | Scheduled jobs |
| `g ,` | Settings |
| `g n` | Settings › Channels |
| `g m` | Settings › MCP |
| `g k` | Settings › Skills |
| `g a` | Settings › Agents |
| `g y` | Settings › Memory |
| `g e` | Settings › Environment |
| `g l` | Settings › Logs |
| `g v` | Settings › Approvals |
| `g o` | Home (the former Overview chord) |

### Chat

| Keys | Action |
| --- | --- |
| `Mod+\` | Show or hide the workspace panel |
| `Mod+J` | Switch agent (chat and New session) |

### Composer

| Keys | Action |
| --- | --- |
| `Enter` | Send (or `Mod+Enter`, per Settings › Appearance) |
| `Shift+Enter` | New line |
| `/` | Open the slash command menu |
| `ArrowUp` | Edit the last message (empty composer) |
| `Alt+ArrowUp` | Take the newest queued message back into the composer |
| `Tab` | Use the suggested next prompt (empty composer) |

> [!NOTE]
> Single-key shortcuts and chords are ignored while focus is in a text field
> and while a dialog is open. `Mod+` shortcuts (the palette, the sidebar, the
> overview, New session, the workspace panel, Switch agent) also work from the
> composer.

## Settings

Everything you configure lives under **Settings** (`/control/settings`, or
**Settings** in the menu). A **Search settings** field at the top of its
sidebar matches section names, descriptions and field labels; choosing a field
opens its section and focuses it. `/control/settings` itself shows the active
provider and model, readiness, and a **Setup checklist**: every part the
gateway reports on (provider, router, search, channels, memory embeddings,
image generation, audio), the ones that need attention first, each a link to
the section that fixes it. On a phone the sidebar and a section never share
the screen: a section opens on its own with **All settings** above it to go
back to the list.

Every page uses one layout: the section's icon, title and description, with
the page's own actions (**Refresh**, **Add …**, **Export**) top right. Each
card inside is titled the same way (icon tile, title, one line of
description, the card's own actions on its right). Forms say **Save** wherever
they write: sections that edit the configuration use the docked save bar, and
the catalog forms (Providers & Routers, Web search, Media, Guided setup) end
with their own **Save**, showing **Unsaved changes** and **Discard** while
edited. Appearance and other browser-only preferences apply at once.

| Group | Section | Holds |
| --- | --- | --- |
| General | Appearance | Theme (System, Light, Dark), text size, send shortcut, show thinking, visual effects. Browser-only; applies at once. |
| General | Notifications | The Web Push toggle for approval notifications. |
| Connections | Gateway | Connection URL, auth mode, version and identity; change credentials, reconnect, disconnect, restart. |
| Connections | Channels | Adapter status, pairing approve, deny and revoke (Telegram, and Discord, Slack or MS Teams with pairing on), and the channel setup dialog. |
| Agents | Agents | Create, edit and delete agents. **Customize** starts an editable copy of a built-in agent with a new ID. Set a description, tools and enabled status. Leave Provider and Model blank for gateway defaults. Model alone uses the gateway provider. To change provider, fill in both fields. See [agent models](agents.md#choose-a-provider-and-model). **Subagents at once** is the agent's `subagents.max_concurrent_children`, a whole number from 1; blank follows the gateway's default (see [subagent lanes](configuration.md#subagent-lanes)). Saving it keeps the agent's other `subagents` settings. Expand **Advanced** to set the workspace and agent directory. |
| Agents | Approvals | The [permission mode](approvals-and-permissions.md#permission-modes) (Ask, Auto or Bypass permissions; writes `permissions.mode`), setup requests from chat, remembered browsers, pending requests (with **Refresh**). |
| Capabilities | Providers & Routers | The language model (provider, current values, router support), Pilot Router mode, judge / safety-net / Jev settings, translation cap and the tier table including the image tier, subscription logins. Every model is picked from the provider's own list, with a search field. |
| Capabilities | Web search | Web search and X search setup, X search sign-in. |
| Capabilities | Skills | Installed, partner and community skills; install, remove, update, dependencies, missing env keys. |
| Capabilities | MCP | The runtime toggle, servers and presets, connect and disconnect, OAuth. |
| Capabilities | Memory | Curated memory, the knowledge base, raw sources, search, reindex, embeddings. |
| Capabilities | Learning | Owner-only review of habits learned from your own conversations: the on/off consent, suggestions waiting for review (accept, edit to a fixed variant, dismiss), accepted preferences (revoke), corrections, workflow skill drafts for download, and **Clear everything**. A paired device signs every change. |
| Capabilities | Media | Image generation and audio. |
| Security | Environment & secrets | Set, unset, reveal and import environment variables and API keys. |
| System | Updates | Check for and apply updates, with the preflight. |
| System | Advanced | The full configuration editor: a form built from `config.schema`, or YAML. |
| System | About | The version and third-party licenses. |
| Diagnostics | Health | Doctor findings with fix steps, marked when diagnostics are incomplete, a repair is pending or the config does not match. |
| Diagnostics | Logs | The live log tail, filters, follow and export. |
| Diagnostics | Debug | Snapshots of status, health, doctor, models and the last heartbeat, recent events, and (with diagnostics enabled) a manual RPC tool. |

**Guided setup** (`/control/settings/setup`) walks through provider, router,
extras (search, memory embeddings, image generation, audio) and a finish
summary. While setup is incomplete, a prompt at the top of the console links to
it; while that prompt shows, the update notice waits (one bar at a time) and
the Settings overview leaves out its own **Open guided setup**. The catalog forms (Providers & Routers, Search, Media, Guided setup) start from
the saved values and send every field they show, because each onboarding
operation rewrites its whole section. Only providers the gateway can run are
offered.

A model field (the provider's model, the judge model, each tier) opens the
chosen provider's models with a search field on top: type to narrow by id or
name, or use an id the list does not have. The list comes from `models.list`;
for a provider that is not the active one the gateway asks it directly with its
saved connection (`providers.probe`, which also sends a one-token turn; a
provider that takes no API key is asked only on **Refresh**). After pasting a key or changing the base URL, **Refresh** in the list asks again with
what the form holds. The image tier lists vision models only.

Search, X search and image generation have an **API key environment
variable** field; a pasted key replaces it for that save. Unless the catalog
requires it, that field (like the provider's) sits under **Advanced connection
settings**. X search has an
**Enable X search** switch, shows which xAI credential is in use, and offers
**Sign in with xAI** or **Sign out of xAI**.

**Advanced** builds its form from the gateway's `config.schema`: enum
values become choices, descriptions become help, sensitive fields are masked
until revealed, read-only keys (`host`, `port`, `config_path`, `auth.token`,
`auth.password`) are shown but not editable, and a key the schema does not
describe is still editable, typed from its value. Each row is labelled with its
schema title, or its last key written as words (`base_url` → "Base URL"), with
the dotted config path beside it; groups are named the same way (`tls` →
"TLS"). A read-only text value is shown as is, without quotes. A filter box
narrows the rows by title or path. Optional values offer a **Default** choice (booleans and enums) or are
unset when emptied (text). A JSON value that does not parse is marked and
blocks Save. The YAML view applies the whole document with `config.apply`. On a
paired device, whose writes are signed, it instead has the gateway read the
text (`config.parse`, which changes nothing) and signs a `config.patch` of only
the settings that differ from what was loaded, so the confirmation lists each
one; a removed key is sent as its whole enclosing section, and an edit that
removes a top-level section is refused there. There the YAML view takes no
anchors or aliases (`&name`, `*name`, `<<: *name`): write the value out. The
gateway takes no signed YAML text. Its
draft is kept when the configuration changes underneath it, with a notice. It
cannot be applied while form edits are pending, and the form is read-only while
a YAML draft is pending; its button is **Save YAML**. **Refresh** (top right)
loads the current configuration (disabled while there are unsaved edits).

The hub reads one redacted `config.snapshot` composite for a coherent view of
the catalog, readiness, active configuration, revision, persistence target,
restart state, and runtime/disk coherence. Writes use the narrowly scoped
onboarding operations or `config.patch` / `config.apply`; the snapshot itself is
read-only.

### Configuration write safety

Every section that writes the gateway configuration keeps unsaved edits in a
sticky save bar ("2 unsaved changes", **Review changes** as `path: old → new`,
**Discard**, **Save**), and asks before you navigate away with edits. A newly
typed secret is masked in **Review changes**. Each write carries the revision
the first edit was made against as `expectedRevision`. If another client saved
in the meantime nothing is written: **Load latest** loads the newer configuration
and **Overwrite** reapplies your edits on top of it; when a refetch shows the
configuration moved while edits are unsaved, that choice is shown straight
away. A validation error is shown at the field it names and every edit stays in
place. While the gateway reports a pending restart (`config.snapshot`'s
`pendingRestart` / `restartReasons`), a notice docked at the bottom of the
section (where the save bar was, so the page does not move) names the reasons and offers
**Restart gateway** or **Later**; it appears for restarts caused by any client
and survives a reload, and **Later** hides it until another change needs a
restart. A one-time secret (a provider, search, media or Jev key) is cleared
from the form immediately after a successful write, even when the follow-up
refresh cannot complete.

Gateway configuration writes are persist-first transactions:

1. validate a cloned candidate configuration;
2. verify `expectedRevision` and the live/disk coherence state;
3. atomically persist the candidate;
4. update the running configuration;
5. hot-apply the adapters that support it.

If persistence fails, the running configuration and runtime adapters remain
unchanged. If persistence succeeds but a hot-apply adapter fails, the persisted
configuration remains authoritative and the gateway records a pending restart
reason instead of reporting the change as fully live.

An external edit to the active config file is fail-closed. In that state,
`config.snapshot` returns `revision: null`, `diskDiverged: true`, and
`writeBlocked: true`; Settings explains why, offers **Refresh**, and disables
the writes of Guided setup, Providers & Routers, Search, Media and Advanced until
the file is reloaded. Reload or restart the gateway with that file before
editing again. Refreshing only the browser cannot reconcile a stale running
configuration.

`host`, `port`, `config_path`, `auth.token`, and `auth.password` are display-only
in Advanced. The WebSocket config mutation RPCs reject attempts to retarget the
active config file or replace runtime-owned authentication credentials. Other
authentication settings, such as `auth.mode`, remain editable and may require a
gateway restart — `auth.mode` accepts only `none`, `token`, or `trusted-proxy`,
and any other value is rejected by the mutation RPC rather than saved.

Restart reporting is deliberately conservative. Mutation responses expose
`restartRequired`; subsequent snapshots expose cumulative `pendingRestart` and
`restartReasons` for boot-captured settings and failed hot applies. This covers
areas such as memory, channels, sandbox/bind posture, task runtime, server
middleware, MCP discovery, tools/skills loading, state paths, heartbeat, and
diagnostics. Treat a restart advisory as part of completing the change rather
than as a save failure.

### MCP

Open **Settings › MCP** to add and manage external MCP connections. The
screen supports local `stdio`, legacy SSE, and Streamable HTTP servers. Remote
servers can use custom headers or OAuth. Editing a server changes only the
fields in the form: `enabled`, `cwd`, `env`, `tool_filter` and its other keys
stay as they are. Changing between a local process and HTTP drops the keys that
only the old transport uses. Arguments are separated by spaces; put one that
contains spaces in quotes. OAuth tokens are stored separately
from `config.toml` in the AgentOS state directory. AgentOS applies mode `0600`
inside a `0700` directory on POSIX systems; Windows uses the current user's
state-directory ACL.

The runtime switch and a one-line summary come first, then **Configured
servers** with their state and actions. **Add server** opens a dialog that
starts from **Custom** or from a preset. A preset fills in the form and shows
what the server is for, how it signs in, its setup guide and its risk. It
connects nothing by itself: **Apply** stages the server, **Save** writes it, and
**Authorize** on its row signs in. If a server already uses the preset's
endpoint, whatever its name, the dialog edits that one. If another server has
the preset's name, the new one gets a number.

A server that failed to connect, or stopped, shows **Reconnecting** while the
gateway tries it again by itself, with its last error and the time of the next
attempt. **Connect** tries at once.

The Robinhood agentic trading preset adds `robinhood-trading`:

```text
https://agent.robinhood.com/mcp/trading
```

It is configured as Streamable HTTP with OAuth, and its tools load without a
gateway restart. Its brokerage warning also stays on the server's row until it
is connected. Agentic trading involves significant risk. Review the server's
access and action permissions before authorizing it.

### Skills

Open **Settings › Skills** (`/control/settings/skills`) to see what is installed
and what the agent can actually reach.

The **Installed** tab groups cards by where a skill came from, not by which
directory holds it:

| Group | Contains |
| --- | --- |
| Partners | Skills published by an AgentOS partner |
| Shipped with AgentOS | Skills that ship with the release |
| Installed from a hub | Skills you installed with `agentos skills install` or from this screen |
| Your local skills | Skill directories you added yourself |

Partners wins over the other three, so a partner's skills stay under one
heading whether they shipped with AgentOS or you installed them from that
partner's hub. Partner identity comes from an allowlist inside AgentOS: a skill
manifest can only select a recognized publisher by id, so a third-party skill
cannot borrow a partner's name, link, or logo by writing them into its own
frontmatter. Only a skill that ships with the release may select an id at all —
an installed one is branded by the hub catalog row it came from — so dropping a
directory into a skills path cannot put a card in the Partners group.

The storage layer (`bundled`, `managed`, `personal`, …) is still shown, as a
chip on each card, because it decides which skill wins a name collision. It no
longer decides what heading the card sits under.

**Update** and **Remove** follow what the install record actually supports
rather than the layer. A hub-installed skill whose files no longer sit where
the lockfile recorded them keeps Update — an update re-fetches by identifier —
but loses Remove, and the dialog says why instead of offering a button that
would fail.

#### Ready is not the same as offered

A card's status dot answers "is this skill set up". A second, separate label
answers "is the agent being offered it right now", and a skill can be fully
ready and still withheld. When it is, the card and its dialog say which of
these applies: the manifest disables model invocation, a requirement is
missing, a tool it needs is not enabled in this session, a native tool
supersedes it, relevance filtering skipped it for that message, or the injected
skills block hit its character budget. Nothing is shown when the skill is
offered — the absence of a label is the normal case.

#### Partner catalogs

The **Bankr** and **Aeon** tabs list optional skills. Check each card for
setup requirements before installing. See [market research and trading skills](features/agentic-trading.md#partner-trading-skills)
for examples. Removing a catalog from AgentOS leaves previously installed
skills under **Installed**, where you can uninstall them.

#### Community tab

Browsing and searching a hub also surfaces skills you have already installed
from that source, including ones the catalog does not list — a skill installed
straight from a GitHub URL appears alongside catalog rows rather than vanishing
from the page it was installed on. Installed rows are marked and appear after
catalog results. Installing or removing a skill updates the Installed marker
immediately, without a page reload.

### Environment

Open **Settings › Environment** (`/control/settings/environment`) to manage the
variables in `~/.agentos/.env` without touching a shell.

Variables are grouped by what needs them — LLM provider, search, memory, each
installed skill, and your own additions — with the description and, where the
skill declared one, a link to where the credential is obtained. A skill listed
as needing setup can be fixed from its own dialog in Settings › Skills too: the
Missing block offers **Set &lt;VAR&gt;** next to the existing install action.

A variable that is not set but is already obtainable elsewhere shows a **Use
&lt;source&gt;** button instead of asking you to go find a value — today that is
the GitHub CLI for `GITHUB_TOKEN` and `GH_TOKEN`, when `gh auth login` has been
run. Deciding whether to offer it never reads the credential, and importing
only happens when you click. The imported value is a copy and will not follow
that tool's own rotation.

Values are masked. **Reveal** asks for confirmation, is rate limited, writes an
audit line, and hides the value again after thirty seconds. Setting a variable
applies it to the running gateway, so a skill that was ineligible becomes
eligible immediately — on this screen, in Settings › Skills, and for the agent
itself on its next turn. Provider keys additionally need a restart, and the
screen says so when that is the case.

Two things the screen deliberately makes visible:

- **Locked variables.** Names that steer subprocess execution or AgentOS
  runtime posture, or outbound routing (`PATH`, `LD_PRELOAD`,
  `AGENTOS_AGENT_PERMISSIONS`, `HTTP_PROXY`, …) show a lock instead of an edit
  control. See
  [configuration.md](configuration.md#what-cannot-be-written-through-agentos).
- **Shadowed variables.** If the shell that started the gateway exported a
  variable, that value wins over the file and editing here has no effect until
  the export is removed. The screen warns rather than letting you save
  repeatedly and conclude it is broken.

### Logs and diagnostics

For local diagnosis:

```sh
agentos diagnostics on
agentos gateway status
agentos doctor
```

Use Settings › Logs and Settings › Health to correlate provider readiness, channel
state, session state, and user-visible errors.

## Chat Sessions

### Layout

The chat workspace is one centered column. Your messages are right-aligned
bubbles; each reply opens with the agent's name (and the model, when known),
then full-width prose. Tool calls and reasoning gather in an activity block
that stays folded into one line while the turn runs (**Working… · N tools**,
once it has run two or more) and reads **Worked for …** when the turn ends. Hover or focus
a message to copy it as Markdown or see when it was sent. The header shows the session title (its
name, else its first message, else **New conversation**; activate it to rename
in place), the agent switcher chip, the channel, the session ID (activate it to copy
the full key), the workspace panel toggle and a ⋯ menu (Rename, Compact, Reset
session (confirmed first), Export as Markdown, Copy session key). It stays visible while the transcript scrolls.

### Agent switcher

The agent chip at the left of the chat header (on narrow headers and phones
just a round button: the agent's avatar fills it, and `main` shows the AgentOS
mark) opens the agent switcher, as does `Mod+J` and the
palette action **Switch agent…**. It is a searchable list of the agents from
`agents.list`, each with its avatar, name, id, model and when it was last used.
Search matches name, id, description and model. With five or more agents a
**Recent** group lists the three used last; an agent that is switched off is
greyed and cannot be chosen. The current agent has a check. Arrow keys move,
`Enter` opens, `Mod+Enter` starts a new chat, `Escape` closes and returns focus
to the chip. Under 768 px the list opens as a bottom sheet. On a touch screen
(coarse pointer) a tap opens it without focusing the search, so the keyboard
stays down; opened from the keyboard (`Mod+J`, `Enter` or `Space` on the chip,
or the command palette's **Switch agent**) the search is focused whatever the
pointer.

Choosing another agent opens that agent's newest session (top-level, open, any
channel). When the loaded sessions hold none for that agent, the console asks
the gateway for the agent's own newest 50 (`sessions.list` with `agentId`) while
the row shows a spinner, and opens a new chat on it if there is none, the
request fails or the gateway does not answer within 8 seconds. The server-side
filter needs a gateway that has the `agentId` parameter; an older gateway
ignores it and returns everyone's newest 50, which the console sorts through
like the loaded list, so an older session may still be missed. Closing the
switcher while it waits cancels the move. **New chat** on a row (or `Mod+Enter`)
always starts a fresh session, also while a lookup waits (the lookup is
dropped). The current session is left as it is. On `/new` choosing an agent
re-aims the page and keeps the draft. The switcher does not change the agent filter of the
Sessions list.
**New agent…** opens Settings › Agents with the new-agent form (`?new=1`); on a
console that has not proved the operator it is disabled with the reason and
makes no request. **Manage agents** opens Settings › Agents. With only `main`
registered the chip still shows and offers **New agent…**.

Opening, reloading or switching to a session lands on its latest message.
While you are at the end of the transcript, new content keeps the latest in
view. Scroll up and following pauses — the text you are reading does not move —
and a **Latest** button appears when new content arrives; activate it, scroll
back down, or send a message to follow again. Reaching the top loads older
history above without moving what you were reading; a first page too short to
scroll loads older messages on its own. Older history you loaded stays when a
turn ends.

A part you open by hand (**Worked for …**, a tool's details, **Thinking**) keeps
the line you pressed where it is: if the end goes out of sight by it, also later by
what the part loads, following pauses and **Latest** is offered, and closing that part
takes you back to the end unless you have scrolled since.

The line that gathers the work of a turn (**Working…**, then **Worked for …**) stays open
when the turn ends, also when its history comes late. One exception: a turn that was
started elsewhere (in a channel, by an automation), when you send the next message before
its history is there. The details of a tool stay open with that line, unless the agent
wrote something between its calls: then that text takes its place among them, and details
opened after it are closed. A turn with fewer than two tools shows its work in the open
while it runs; when it ends with an answer, that work goes into a **Worked for …** that is
closed, and what you had opened is out of sight.

A turn the gateway resumed after a restart shows the note "The gateway
restarted during this reply; the agent picked it up again." above the reply,
instead of the instruction the gateway sent to resume it.

Between sending and the first output the transcript shows **Working on it**.
Messages waiting on the gateway (queued from another tab or channel, or about
to be added to the running turn) are listed below the conversation. The first
message of a new session is there as the chat opens, before its history has loaded.

### Turns, tool rows and Markdown

Once a turn finishes with an answer, the reasoning, commentary and tool calls
before the answer fold into one **Worked for 42s · 3 tools** disclosure; the
answer stays fully visible. While a turn runs, its tool calls and reasoning
fold into one **Working… · 4 tools** disclosure as soon as it has made two
calls; the summary names the call in progress, opening it shows every row,
and the agent's text stays visible below it. A turn with a single call so far,
or one that ended without an answer, stays expanded, and a failed tool call after the answer stays visible
below it. Folding only changes the display; history is untouched. A turn looks
the same after a reload as it did live.

Each tool call is a compact row: icon and name, a short detail (the command,
query or path), its state (running, done or **Failed**, always with an icon and
the word as well as the colour) and its duration once it finishes. Activate the
row (click, Enter or Space) to see its arguments and result. A long result shows
a preview and **Open in side panel**.
Consecutive tool calls and reasoning read as one activity thread, and content
that arrives while a turn runs eases into place; history does not animate.

Markdown in messages is sanitized: scripts, event handlers, `javascript:` links,
HTML classes written by the model and anything outside an allowlist are
removed. Images in replies load only when they are inline (`data:` PNG, GIF,
JPEG or WebP) or local (`blob:`); any other image, including same-origin and
protocol-relative ones and image buttons (`<input type=image>`), is shown as a
link. QR codes (`agentos-qr:`) are drawn
locally. Task-list checkboxes are read-only. Links to other sites open in a
new tab with `rel="noopener noreferrer"`. Code blocks are highlighted in colours
that suit the theme and have a **Copy** button; wide code and tables scroll
inside their own box.

A turn that fails shows its reason inline with **Try again** (resends the
message) and **Edit message** (puts it back in the composer); both stay after
the conversation reloads, and a tool call the failed turn left unfinished stops
spinning. A message that
could not be delivered during a connection drop shows **Not sent** with
**Retry**.

### Composer

The composer grows with your text. Settings › Appearance chooses the send key:
**Enter** (Shift+Enter for a new line) or **Ctrl/⌘+Enter** (Enter for a new
line). An Enter that confirms an input-method composition never sends, and on
phones Return always adds a line — use the Send button. Each session keeps its
own unsent draft (and staged attachments) while you switch sessions.

Under the text field: attach files (also paste or drop them; they appear in a
tray with remove buttons), the **Model route** picker (Auto/Pilot Router, or
**Default · <model>** when the router is off, a pinned tier, or a named model —
the session's route hold; a search field on top narrows the list), the
**Capabilities** menu (permission mode, Pilot Router, visual effects)
and the session's token and cost readout. The Capabilities menu's **Permission
mode** choice (Default, Ask, Auto, Bypass permissions) sets the mode for chats
from this browser; Default follows `permissions.mode`. Send is disabled, with the reason, while an attachment is still
uploading.

**Voice input.** The microphone button left of Send turns speech into text. It
is switched on when the gateway has an AgentOS Connect API key: create one at
[connect.useagentos.dev/api-keys](https://connect.useagentos.dev/api-keys) and
add it as `AGENTOS_API_KEY` in Settings › Environment; the button turns on the
next time a chat opens. Click it to start: the text field becomes a live
waveform that moves as you speak, with the time recorded so far. The check
button, or Ctrl/⌘+Enter, stops and transcribes; the cross, or Escape, discards
the take. The text is added after whatever is already in the composer, so you
can read it over before sending. A take ends by itself after five minutes, and
switching sessions discards it. The browser asks for microphone access the
first time, and only offers it on HTTPS or localhost: on a console reached
over plain HTTP by address the button says so instead of recording. Recordings
go through your gateway to the AgentOS speech service and are paid from the
key's balance; if the balance is too low, the key was revoked, or Speech is
switched off for that key in Connect, the console says which.

Type `/` at the start for the slash command menu (arrow keys, Enter, Escape).
Only commands the gateway lists run; any other text starting with `/` (a file
path, say) is sent as a message. Start a message with `//` to send a leading
slash literally (`//etc` sends `/etc`). The output of commands such as `/model`
appears in the conversation as a local note: it is not sent to the agent and
not kept in history.

After a turn ends the composer may show a suggested next prompt as its
placeholder; press Tab on an empty composer to use it.

The main button follows the session: **Send** when idle, turning into **Stop**
while a turn runs (calls `chat.abort`), with **Queue** next to it once you have
typed something. After Stop the turn shows **Stopping…** while the gateway winds it
down, and the button reads **Stop now**: pressing it (or Escape) again sends a
second `chat.abort`, which ends the turn at once. A refused stop is reported. Messages sent while a turn runs
wait in a queue kept per session for the life of the tab (switching sessions
keeps it). They are listed above the composer, where each can be edited or
removed. The queue sends its next message when the turn ends normally or a
compaction finishes; after Stop or a failed turn the queued text comes back
into the composer instead. Answers to question cards and **Try
again** also wait in the queue while a turn runs. Escape (outside an
input-method composition) stops a running turn, or with nothing running takes
the whole queue back; Alt+↑ takes back the newest queued message.

The console takes the gateway's word on whether a turn is running. Opening a
session in the middle of a run shows the run so far (its text and tool calls,
with a note when earlier output was cut); a reconnect replays from the
last event seen. If live updates were missed, a toast says so and the
conversation is reloaded, and a running turn with no events for 210 seconds is
checked against the gateway again. Long replies are drawn once per frame.

### Workspace panel

The workspace panel opens beside the conversation with the panel toggle in
the chat header (or `Mod+\`). It holds tools and transcript items as tabs in
one strip:

- **Files** browses the session agent's workspace, read-only: a tree that
  loads each folder as you open it, a name filter for the open folders,
  Refresh, and the selected file with its path as breadcrumbs. Source is
  shown with line numbers and syntax colours, Markdown rendered (or as
  source), images inline; PDFs open in a new tab. A binary file, or text
  past the first 1 MB, says so instead of showing garbage. Copy path and
  Download sit beside the file. Credentials, keys, dotfiles, databases and
  links never appear, as for the desktop's file browser. A tool row that
  read or wrote a workspace file (`read_file`, `write_file`, `edit_file`,
  `list_dir`, `publish_artifact`, `apply_patch`) offers **Open in Files**;
  a relative link in a Markdown file opens its target there too.
- **Browser** shows the browser the session's agent drives with its
  browser tool: a page image refreshed every two seconds while the tab is
  on screen, the browser's tabs, an address bar, Back, Forward, Reload and
  Open in your browser. It says so when the browser tool is turned off,
  the engine is not installed or attach mode is unconfirmed; a session with
  no browser yet offers **Start browser**. Addresses go through the browser
  tool's own allowlist and private-network checks, and a page on a private
  address is not captured. Clicks and typing on the page stay with the
  agent: the view does not forward input. A browser tool row offers **Show
  browser**.
- **Session** shows what the session did beyond its transcript (see
  [Session tab](#session-tab) below): its workspace changes and the
  subagents it spawned.
- **Tool output**, **artifact** and **reasoning** tabs open from the
  transcript (**Open in side panel** on a long result, an artifact card).
  An artifact tab shows an image, or Markdown, plain text or an HTML page
  of up to 1 MB (HTML in a sandboxed frame, scripts off), and offers any
  other file as a download.

The **+** button opens a tool; a gateway too old to offer one lists it as
unavailable. Drag a tab to reorder it (or `Ctrl+Shift+←`/`→` on a focused
tab), close it with its × (or Delete), and use the arrow keys to move
between tabs. Closing the last tab closes the panel. The panel's layout
menu docks it to the right or the bottom, or expands it over the chat;
drag its edge or use the arrow keys on it to resize (both follow the
page's reading direction). When the chat pane is too small to share, the
panel takes its place until there is room again. Escape, or the panel's
hide button, hides it and returns focus to where you were.

Each session keeps its own panel layout in the browser: whether it is
showing, the open tools and their order, the selected tab, size and dock.
A session with no saved layout starts with the panel closed. Tool output,
artifact and reasoning tabs last until you leave the session. On phones the
panel is a full-screen sheet.

Only the panel's components and styles live under `frontend/src/web/`. What
is not interface is shared with the desktop app from `frontend/src/lib/`: the
wire shapes and query hooks (`workspace-files.ts`,
`workspace-files-queries.ts`, `browser-view.ts`), the Files view controller
(`workspace-files-view.ts`), the Browser view's state machine
(`use-browser-view.ts`), paths in tool calls (`workspace-paths.ts`), method
gating (`gateway-methods.ts`) and source highlighting (`code-highlight.ts`).

#### Session tab

Open **Session** from the empty panel, the **+** menu or the command palette
(**Open Session in the workspace panel**). It has two groups.

![Session tab with three finished subagents and Changes +83 −6](assets/session-panel/session-panel-dark.png)

**Environment** holds one row, **Changes**, with the lines added (green) and
removed (red, shown when there are any) in the agent's workspace since the
session's first checkpoint (`checkpoints.summary`). A thin line separates it from Subagents. The count is net: it
compares that checkpoint with the workspace as it is now, so edits made there
by anyone after that point count too. A session that only read files has no
checkpoint and says **None yet**; with checkpoints turned off it says **Off**.
On a gateway that does not offer `checkpoints.summary` the group is not
shown; a refusal (the gateway may refuse an agent's connection for another
session) is an error with **Retry**, not a hidden row. When the gateway could
read only some of the session's workspaces, the row and the view's title add
**may be incomplete**.

The row's chevron opens the changes: the changed files with their status
(added, modified, deleted, renamed) and per-file counts, and the selected
file's unified diff with diff colours (`checkpoints.diff`). A binary file
says so instead of showing a diff, a diff past the gateway's cap (256 KiB)
says it shows only the beginning, and a session without checkpoints, with
checkpoints off, without git on the gateway's machine, or whose checkpoints
could not be read explains which. When the session touched several
workspaces, each path starts with the workspace's short name
(`api/src/app.py`): the console shows the gateway's `display_path`, never an
absolute host path. A cut diff says how much it shows when the gateway knows
the whole size ("the first 256 KiB of 3 MiB"). Bidirectional control
characters are removed from every path and label it shows. The file list sits beside the diff when the
panel is wide enough and above it otherwise. **Refresh** asks again past the
gateway's short cache; **Session** goes back.

**Line notes.** The diff's line numbers take notes: click a number to note
that line, then Shift-click another number in the same hunk to note the range,
write the note (Markdown, sent as you typed it) and **Save note**
(Ctrl/Cmd+Enter). A note shows under its last line with **Resolve** /
**Reopen**, **Edit** and **Delete**. It is anchored by the file, the text of
the noted lines and the hunk, so it follows its lines when the diff changes;
when those lines are gone it is listed under the diff as **Outdated**. Notes
are kept by the gateway per session (`sessions.diff_notes.*`, at most 200), so
they survive a reload and show in every console open on that session.
**Send N notes** places every unresolved note, of every file (opened or not),
against the diffs as they are now and shows the exact message it will send to
this session; only **Send** there sends it, once, through the same send as the
composer. **Cancel** sends nothing. Each note is its range and, under it, its
text quoted line by line, so a note can never pass for another:

```text
Notes on your changes:

- src/app.py:L10-L12
  > Use a context manager here.
- src/app.py:L40 (removed lines)
  > Keep this check.
```

A sent note says when it was sent and stays until you resolve it, so an
unresolved note goes again with the next batch. A note whose lines have
changed since says "(lines changed since)" in the message, one on a file that
is no longer in the change list "(file not in the change list now)", and one
whose diff cannot be read "(diff not readable now)"; the step counts them
above the message. From a browser signed in with a passkey, saving a note asks
for the passkey (the notes become your own message when sent).

![Changes view with the file list and the diff of src/ci/runner.py](assets/session-panel/session-changes-wide-light.png)

![Changes of a session that used two workspaces, paths prefixed with the workspace name](assets/session-panel/session-changes-multiroot-dark.png)

**Subagents** lists the runs the session spawned, in spawn order
(`sessions.children`): the run's own avatar with a status badge (queued,
running, done, failed, cancelled), the run's label (its session name or the
first line of its task, cut with an ellipsis; the whole label is in the
tooltip, with the agent's name when the gateway gives one) and how long it
ran: `48s`, `2m 13s`, `1h 04m`, counting every second while it runs and the
page is in front (the gateway's `duration_ms` is used once it ended). Finished
rows are drawn in the muted text colour, the running one at full contrast,
and its badge is a filled disk with a pulsing ring (a slow breathe under
reduced motion). A failed run that timed out, was abandoned or was
blocked by a request hook says so in
its name for screen readers and in the tooltip. Click a row, or focus it and
press Enter, to open the child's session (a modified click opens it in a new
browser tab); ↑ and ↓ move between rows. The list scrolls on its own, and more
rows load as you reach the end of a long one: one page by itself, then
**Show more** on request.

![Running, failed, cancelled and queued subagents](assets/session-panel/session-panel-states-dark.png)

A run that was refused tool calls still ends **done**, so its row says so
beside the duration: `0s · 3 refused` (`blocked_tools` on the
`sessions.children` row). The tooltip and the row's name for screen readers
list each refused tool with the reason it was given, and the completion card
in the transcript reads **Refused tool calls: …**. A harness that worked in a
managed worktree adds its worktree path, branch and diff stat to that card.

A subagent can say what it is doing with its `set_status` tool: a phase
(**Working**, **Blocked**, **In review**, **Done**) and a one-line note. The
row shows it as a second, muted line under the label (red while blocked), the
tooltip repeats it, and the session list's child row says it after the state.
The note is the agent's own text, shown as plain text only. A retried child
says which attempt it is in its name for screen readers (`attempt 2`).

![A done subagent whose row reads "0s · 3 refused"](assets/refused-tools/session-row-refused-light.png)

![The same, dark](assets/refused-tools/session-row-refused-dark.png)

Each subagent has its own avatar: a small robot face on a coloured tile
(twelve tile colours, five heads, five tops, six kinds of eyes and four
mouths: 7,200 avatars). There is one rule: the avatar is drawn from the
child's session key and from nothing else. The same key draws the same avatar
on every load and every machine, in the list and on the transcript's card,
whatever the other subagents are, the order they are listed in, how many rows
have loaded and which gateway lists them; nothing is fetched or stored for it.
Many children of one agent still look different, but two rows can share a tile
colour, even next to each other; their faces tell them apart. Under the status
badge the face is drawn slightly smaller, clear of the badge. Avatars of
finished runs are slightly desaturated; nothing on them moves. The avatar is
decorative: a row's name for screen readers is its label, state and duration.
The generator is one
dependency-free file (`frontend/src/lib/subagent-avatar.ts`), shared with the
desktop app: both draw the same avatar for the same subagent.

| Nine subagents in mixed states, dark | Light |
| --- | --- |
| ![Nine subagents with different avatars, dark theme](assets/session-panel/session-panel-avatars-dark.png) | ![The same list in the light theme](assets/session-panel/session-panel-avatars-light.png) |

![The running subagent's badge, at twice the size](assets/session-panel/session-panel-running-dark.png)

The tab updates live. While it is on screen the console asks the gateway for
every session's `sessions.changed` events (`sessions.subscribe`, once per
connection, again after a reconnect, and `sessions.unsubscribe` when the tab
closes or hides) and refreshes when one names this session as the parent
(`parent_session_key`). It also refreshes when this session's turn spawns a
subagent (the `sessions_spawn` result) or hears one finish, and every five
seconds as a fallback (the first page of subagents only; a hidden page
stops all of it, and the clock too). Each `sessions.changed` of any session
now reaches the console, so the session list refetches once per 1.5 s burst of
them, not per event. A gateway without `sessions.children` gets the
subagents from the session list instead (the newest 500 sessions), and the
tab says so.

When the gateway refuses the list (an agent's connection asking about another
session), the group shows an error with **Retry** in place of the rows, also
when the refusal comes after the list had loaded: the rows are not left on
screen as they last were. The tab asks again only on **Retry**, or for another
session.

The transcript's subagent result card has an **Open session** link to the
child's session and shows the child's avatar, the same one as its row in the
Session tab (both draw it from the child's session key).

| Bottom dock | Narrow panel | No subagents yet |
| --- | --- | --- |
| ![Session tab docked at the bottom](assets/session-panel/session-panel-bottom-dark.png) | ![Changes view in a 300 px panel](assets/session-panel/session-panel-narrow-dark.png) | ![Empty Session tab](assets/session-panel/session-panel-empty-dark.png) |

The tab and its changes view are loaded only when opened, with their own
styles (`web/styles/session-panel.css`) and copy (`i18n/en/webSession.ts`).
Its components live in `frontend/src/web/features/chat/panels/session/`; the
logic and the data hooks are in `frontend/src/lib/session-panel/`, shared with
the desktop app's own Session tab (see `docs/desktop-app.md#session`).

How a subagent gets from a spawn to a row here, and which gateway methods the
tab reads, is drawn in
[`architecture.md`](architecture.md#subagent-lifecycle-and-the-session-panel).

### Approvals

When the open session's turn needs an approval, the request is the upper part
of the composer's panel, with a line between it and the field, and the turn
shows **Waiting for approval**. Several requests stand below each other, each
with its own decisions, and scroll when they need more than their share of the
window. Requests from other sessions appear in the approval tray.

Anything the chat's agent asked the trading engine for that waits for you stands
there too, each with its own terms and the time left to decide:

- **Orders**: a swap over the approval threshold, any send or bridge, with what
  leaves, what arrives at least, the price impact and the fee.
- **Liquidity**: adding, removing or collecting fees, with the position, what is
  deposited or received and its limit, the price range, and a warning when the
  position is burned, one-sided or in a pool that runs a hook.
- **DCA plans, price triggers and brackets**: the schedule or price lines, the
  amounts and caps, and whether its trades will ask you again.

On a [paired browser](remote-access.md#signed-requests) each has **Approve**,
which shows the terms and asks for the passkey as on the Trading page, and
**Reject**. On any other connection it says to decide in the desktop app. What
other chats asked for is in the Inbox.

### Locked and unlocked chats (paired browser)

On a gateway with `[auth.devices] mode = "required"`, a chat opened from a
paired browser's passkey session (see
[remote access](remote-access.md#signed-requests)) is **locked** by default:
the agent reads files and runs read-only commands, and asks before every edit
and every other command, whatever the permission mode says. A chip in the
composer's toolbar says where the chat stands:

- **Locked · Unlock**: *Unlock* opens the signing sheet for `chat.unlock`. The
  sheet says what it grants, in the gateway's own terms: this chat runs
  commands and changes files at the gateway's permission mode (Auto, say)
  until it has been idle for `unlock_idle_minutes`, and for `unlock_max_hours`
  at most. Those three terms are inside the signed params, so the sheet says
  exactly what is signed; if they changed on the gateway since they were
  read, the gateway refuses (`chat.unlock_terms_changed`), the console reads
  them again and the sheet shows the new terms for a new touch. It also says
  what it does not grant: from this browser, trading and wallet writes,
  config, environment, skills, agents, schedules and pairing still ask for
  the passkey each time.
- **Unlocked · 12 min · Lock now**: the minutes left before the chat locks
  itself. They are the gateway's own (its end time minus its clock, `now`,
  in the status), counted down on the page's monotonic clock, so a browser
  clock that is off changes nothing. The chat is read again from the gateway
  when the minutes run out, after each turn, on every reconnect, when the tab
  is shown again and on a chat switch, and whenever the gateway pushes
  `chat.unlock.changed`. A gateway that sends no `now` shows **Unlocked ·
  Lock now** with no minutes until the next read. *Lock now* sends
  `chat.lock`, which needs no signature. Locking takes effect at the agent's
  next tool call.

In a narrow composer (a phone) the chip folds to its lock icon in the accent
colour, with the minutes left while unlocked; pressing it is still the action. A screen reader hears the chip's state
and action as its name, and "Chat unlocked." or "Chat locked" when it changes.

While such a chat is locked and open on screen, its own approval cards for
commands offer one more answer beside **Allow once**: **Allow and unlock this
chat**, the same signed answer with `unlock: true` and the unlock's terms
(`unlockMode`, `unlockIdleMinutes`, `unlockMaxHours`) inside the signed
params, so one passkey touch answers the request and unlocks the chat. The
signing sheet says both. A subagent's request shown in its parent chat, a
request seen from the inbox, and a plugin's or an ACP agent's request (the
gateway unlocks for none of these) offer **Allow once** only. The toast says
"chat unlocked" only when the gateway's answer says it unlocked the chat.
**Deny** is unchanged.

Nothing of this is shown in the desktop app, in a console opened on the
gateway's own machine, or with a gateway older than the console (it has no
`chat.unlock.status`): there the chip is absent and the card offers **Allow
once** as before. A locked chat shows no chip when the gateway allows no
unlock (`unlock_idle_minutes = 0`); a chat still unlocked then keeps
**Unlocked · Lock now**, with no Unlock once it locks.

### New session

`/new` (**New session** in the menu, `Mod+Shift+O`) greets you with one large
composer. Its toolbar holds the **Agent** chip (preset to the active one;
the [agent switcher](#agent-switcher), which keeps your text and attachments) and
the **Model route** picker (the chat composer's,
preset to the automatic route); each opens a list with a check on the current
choice. **Start** pins the chosen route on the new session before it sends the
message. In a narrow composer (a phone) every chip folds to its icon. Attach files with the paperclip, by pasting, or by dropping them
anywhere on the page. The starter suggestions under the composer fill it in
(they do not send). **Start** (the round button, or the send key from
Settings › Appearance) creates the session, sends the message and opens it;
while it cannot run, its tooltip and description say why. On a paired
browser (see [Locked and unlocked chats](#locked-and-unlocked-chats-paired-browser))
the toolbar also has the lock chip (here always its lock icon in the accent
colour, with the minutes left while unlocked where there is room; its name
says the state and action), so the first turn need not start locked:
**Unlock** creates the session and opens the signing sheet for it, and
**Start** then sends into that unlocked chat. Changing the agent
afterwards locks the chat made ahead, and **Start** creates another.
If creation fails, the page keeps your message and attachments and shows the
error; if the first message fails, **Start** again sends into the same new
session instead of creating another. If you change agents or leave the page,
the console tries to delete the empty session created by **Unlock** or a
refused **Start**. Opening it from the list keeps the chat and its unlock,
even if the gateway refuses **Start** later. The console also keeps pinned
or renamed chats, chats with messages or pending work, and chats whose
first message may have arrived before a disconnect. A link may preset the choices:
Use `?agent=<id>` to select an agent or `?prompt=<text>` to fill in the first
message. Missing agents are ignored. If the agent list fails to load,
choose **Retry**. The Skills
**Use** button opens chat with the composer pre-filled the same way
(`/chat?prompt=`).

### Model reasoning (thinking)

When the routed model streams reasoning (Anthropic thinking blocks, DeepSeek
`reasoning_content`, or local `<think>` models), the WebUI shows it live in a
collapsible block that folds away as soon as the reply text starts. Replies
whose reasoning was persisted show a collapsed **Thinking** block in history;
the reasoning body loads on first expand (it is not shipped with history
pages).

Turn it off with `control_ui.show_thinking = false` (or
`AGENTOS_CONTROL_UI_SHOW_THINKING=false`) — the gateway then neither streams
thinking events nor serves reasoning bodies. This is WebUI-only either way:
channel adapters (Slack, Telegram, …) never receive thinking.

To approve each file change and command before it happens, set the session's
permission mode to **Ask** in the Capabilities menu (or type `/permissions
ask`). Ask is not a read-only mode: the agent's other tools (messages, jobs,
memory, the browser, HTTP, MCP) are not asked about because of it; see
[What Ask covers](approvals-and-permissions.md#what-ask-covers).

### Agent questions (ask_user)

When the agent needs a decision that is genuinely yours — scope, a
hard-to-reverse action, conflicting instructions — it can call the `ask_user`
tool. The chat renders a question card with clickable options (plus a
free-text field); picking an answer sends it as your next message and the
agent continues from there. Asking ends the agent's turn, so nothing blocks
while you decide, and typing a reply in the composer works exactly the same
as clicking the card. Open questions also appear in the
[attention inbox](#attention-inbox), answerable from there.

## Manual Compaction

Long sessions can be compacted from chat. If no compaction is needed, the UI
reports:

```text
Already within context budget; no compact was applied
```

If compaction is running, wait for its terminal state before assuming the next
message has the compacted context. See
[`features/compaction-and-cache.md`](features/compaction-and-cache.md).

## Artifacts

When the agent publishes a file, the Web UI shows an artifact card. Use artifact
cards for:

- generated HTML prototypes;
- reports and briefings;
- exported data files;
- PDFs, slide decks, images, and other generated outputs.

Images and audio play inline in the card. The console loads them, and every
download, through short-lived ticketed URLs bound to its connection, so no
token ever appears in a page URL. An artifact published as
`application/vnd.agentos.chart+json` renders as an interactive candlestick
chart instead of a download chip — the `gmgn-market` and `gmgn-token` skills use
this for token price charts.

For the chart payload shape, channel delivery limits, and artifact recovery, see
[`artifacts-and-media.md`](artifacts-and-media.md).

## Approvals

Some tools require confirmation. The approvals area gives you a durable
place to approve or deny sensitive actions instead of burying the decision in
chat text.

Use the approvals area when:

- the agent wants to write files;
- a command requires elevated permissions;
- a channel or external action needs human confirmation;
- unattended automation should pause before a risky operation.

Settings › Notifications › *Push notifications for approvals* sends a notification to this
browser for every new approval, even with the console closed (HTTPS or
`localhost` only); see
[Approvals and Permissions](approvals-and-permissions.md#where-a-prompt-reaches-you).

Every approval card (the tray, the chat's own requests, Settings › Approvals and the
Inbox) begins with a sentence that says who wants what: "**builder** wants to run a
command", "wants to write a file", "wants to run an Image Flow". A tool the console
has no sentence for is named. Of a request made over the gateway's API the card
tells only the tool the caller named ("A connected program wants to use deploy"),
and the agent and the session it names as the caller's word, since the gateway does
not say who called. **Details** at the end of that line shows the tool's name and,
unless a caller only claims it, the session. When the request is not of the chat on
screen, a line says where it comes from, such as *Telegram · Ops group*, beside
**Open session**. The command stands below, with **Copy command**, then the folder
it runs in and the variables it is given, then the gate's warning. Each variable has
a line of its own, and what wraps of it is indented. What a browser would not draw
is a sign: a line break, a control character, a blank other than a space, and more
than three spaces in a row, with their count (`␣×300`). In the command its own line
breaks and the indentation of its lines stay as they are; **Copy command** always
gives the command unchanged. A value shows only its length when the variable's name
says that it is a secret, such as `API_TOKEN` or `DB_PASSWORD`, and it looks like
one; **Show** beside it shows it. A path that begins with `/`, `~/`, `./` or `../`,
a URL without a password, a reference such as `$HOME`, anything with a space in it and
anything longer than 8,000 characters are always there to read, and so is every
other value. The full arguments in Settings › Approvals mask nothing. A command or a
list of variables that needs more room than five lines says how long it is: **Show
all 24 lines** opens it in place. Of one with more than 10,000 characters only the
first part is drawn before that, with `…` at its end, and the button gives the
characters. The gate's warning is never cut. **Allow once** and the
other ways to allow are at the start of the row, **Add a reason** and **Deny** at
its end. Where the card is narrow, on a phone and in the tray, they stand in columns
with **Deny** first; Tab follows what one sees in both. **Add a reason** opens a
field and closes it again; a reason goes out only with **Deny**, and only while its
field is open. An answer takes a press only when it has stood in its place for half
a second, and when no other press was made in that time: no click or tap, and no
**Enter**, **Space** or **Escape**. A press that is not taken starts that half
second anew and leaves the focus where it was. So the second click of a double
click, on an attachment that goes away for example, cannot answer what slid under
it, nor can the next **Enter**. When the focus came to an answer without **Tab** and
without a click on it, as it does when a dialog closes, or with a **Tab** in that
same half second, the first key press there after a pause is not taken either; the
next is. The buttons on the Trading page work the same way. **Allow and switch to
Auto** is offered only for a request raised under Ask: under Auto or Bypass
permissions it would change nothing, since Auto still asks before what cannot be
undone and before secret files. Neither it nor **Always allow** is offered where the
gateway marks the request as one it would take and then ignore: **Always allow**
where nothing reads the answer back (Ask with the sandbox off, a patch), and the
switch where the turn is capped below Auto (a paired browser's locked chat, whose
cap only its passkey unlock lifts: use **Allow and unlock this chat** there). On a
coding harness's card the switch is for that harness session's turn, not for the
chat ([ACP agents](acp-agents.md#permission-modes)). While the gateway connection is
down the cards stay listed, with their buttons disabled and the reason shown, since
an answer could not be delivered. A pending approval from another session waits in
the approval tray at the bottom right of every page; it can collapse to a count but
stays until every request is resolved, so the rest of the console and its shortcuts
stay usable. Deciding several approvals one after another sends every decision made
more than half a second after the one before. The [attention
inbox](#attention-inbox) lists the same approvals next to agent questions and
runtime issues.

## Scheduled jobs

**Scheduled jobs** (`/automations`, `g r`) is the former Cron view; the desktop
app and the CLI (`agentos cron`) use the same name. It opens with
**Up next** (the job that runs soonest, with a countdown that ticks every
second, and the next few jobs after it) beside **Next 24 hours**, one lane per
enabled job with a mark for every run. Each job is a row led by its schedule in
words (the editor adds a plain-language explanation with the next runs, worked
out in the job's timezone, UTC when it has none, and shown in local time), with
the cron expression, the next-run countdown, the last run, delivery target,
payload and run health. **New job** opens the editor, which also sets the
failure destination; an empty page explains that scheduled jobs appear there
and offers **New job** and three templates, each opening the editor
filled in. Rows offer **Run now**, **Pause**/**Resume**, the run history with a
summary of the last runs and each run's output, **Edit**, and in the row menu
**Copy ID**, the overlap policy and **Delete** (confirmed first). **Run now**
reports a run that failed, or that did not start (busy, disabled, blocked), as
a failure. Rows refresh live when
a run finishes (`cron.run.finished`) and the page subscribes again after a
reconnect; the job list is also re-read every 60 seconds while the page is
visible. Scheduled jobs covers cron jobs only: DCA mandates, price triggers,
brackets and missions are not shown there (see
[Not in the web console](#not-in-the-web-console)).

### Run health

A job that keeps failing is marked on its row: a **Degraded** badge, the
consecutive failure count and the last error. They come from the `health`
block on `cron.list` (the engine calls a job degraded at 3 failures in a
row); a gateway older than that is read from the job's `consecutive_errors`
and last error with the same threshold. When the job carries an overlap
policy (`concurrency`), the **Overlap** choice in the row menu sets it (`forbid` skips a run while one is going,
`replace` stops the running one, `allow` runs them side by side) through
`cron.update`; it does not appear when the job has no `concurrency`. **Run**
and **Pause** are disabled, with the reason, while the gateway is offline or
after the scheduler answered that it is not running.

## Update Banner

If a newer release of `use-agent-os` is available on PyPI, the status menu
shows an **Update available** badge, and a dismissible notice at the top of
the console links to Settings › Updates (it waits while the first-run setup
prompt is showing). The check matches the 24h throttling
behavior of the CLI update checks. Dismissing the notice suppresses it for that
release version (persisted in local storage); the badge in the status menu
stays. Both honor the global `updates.notify` setting and the
`AGENTOS_NO_UPDATE_NOTICE` environment flag.

**Update now** opens a preflight before anything runs. The update restarts
the gateway, so the preflight lists what that would interrupt: running
sessions (`sessions.list`), scheduled jobs due in the next 10 minutes
(`cron.list`), and pending approvals. A pending approval blocks the update,
with the reason and a way to the inbox; running sessions and due jobs only
warn, and the update starts once you confirm (**Update anyway**). A failed
update is also listed in the attention inbox.

## Not in the web console

The rebuilt console leaves out a few things the previous one had, on purpose:

- **Trading actions.** The Trading page and the LP, DCA, market and
  trigger/bracket cards in chat are read-only (the chat cards still
  refresh). Swaps, sends, bridges, approvals, liquidity changes, creating or
  cancelling orders, DCA plans, triggers and brackets, approving held
  orders, trading settings, a chain sync, and every wallet or vault action
  (create, import, export, rename, remove, unlock, lock) are only in the
  desktop app (and the CLI). Trading settings and a chain sync stay there
  on every connection. The one exception is a **paired browser**,
  where the Trading page approves and rejects what waits for you (an order
  also from its chat and the Inbox), swaps,
  sends, bridges, sets up and controls recurring buys, triggers and
  brackets, revokes allowances, hides tokens, collects, removes and adds
  liquidity, creates the vault, creates, imports, exports, renames and
  removes wallets, changes the vault password and unlock mode, and unlocks
  and locks the vault (see the Trading row under Pages). Off a
  paired browser the page never asks for a vault password, a private key
  or a seed phrase, and never shows one. On a paired browser the Wallets
  view takes private keys to import and shows an exported key: do that
  only on a device and a network you trust, since anything running in the
  page can read what is on it. Its reads still do what any engine read does:
  with `unlock_mode = "auto"` a read can unlock the vault, the portfolio
  read may record which tokens it hides, the liquidity book refreshes in the
  background while the Liquidity view is open, and a Markets search queries
  GeckoTerminal.
- **Engine-run objects in Scheduled jobs.** Scheduled jobs covers cron jobs
  only. DCA mandates, price triggers, brackets and missions are managed from
  the desktop app or the CLI (`agentos trade …`), and on a paired browser
  from the Trading page (missions excepted).
- **The Home recent-sessions panel.** The Sessions list beside the menu shows the
  newest sessions on every page, Home included.
- **Home's Disconnect button.** Use **Disconnect** in Settings › Gateway.
- **Sessions paging.** The rows-per-page selector and previous/next paging
  are replaced by **Show more**.
- **Advanced per-section tabs.** The filter box above the form narrows the
  rows instead.
- **Capability badge chips** on the Search and Media cards. The one-line
  status under each capability carries the same information.
- **Model-id suggestions in the router form**, and the warning when a tier
  names a model id the provider does not list.

## Safety

The Web UI is local by default. If you bind the gateway to a public interface,
configure token auth and network controls first:

```sh
agentos gateway run --listen 0.0.0.0 --port 18791
```

Do not expose an unauthenticated gateway to the public internet. For the
supported ways to open the console from another machine, see
[`remote-access.md`](remote-access.md).

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
