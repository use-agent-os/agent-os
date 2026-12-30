# Browser automation

The `browser` tool lets the agent drive a real Chromium — navigate, read a page
as an accessibility snapshot with element refs, click, type, fill forms, wait,
run JavaScript, answer native dialogs, and take screenshots. It is built on the
[`agent-browser`](https://github.com/vercel-labs/agent-browser) CLI engine
(Vercel Labs, Apache-2.0), a Rust client–daemon that speaks the Chrome DevTools
Protocol directly.

The tool stays **hidden** from the model until the `agent-browser` binary is
installed, the same way `x_search` hides without an xAI key. Once it is
available it is part of every request from the first turn, subagents included:
it is not one of the [deferred tools](../configuration.md#deferred-tools) the
model has to load with `tool_search`.

## Install

```
npm install -g agent-browser
agent-browser install          # downloads Chromium
# on Debian/Ubuntu/Docker, also install system libs:
agent-browser install --with-deps
```

`agentos doctor` reports whether the binary and Chromium are present and prints
this hint when they are missing.

The binary is looked up on `PATH` first. A gateway launched by the desktop app,
launchd or systemd gets a bare `PATH`, so AgentOS then checks the usual npm
global directories (nvm, fnm, Volta, pnpm, Bun, Homebrew, `~/.npm-global/bin`).
Set `binary_path` if yours lives anywhere else.

## Modes

**Managed (default).** The engine launches its own headless Chromium. Nothing to
configure beyond installing the binary. Set `headless = false` to watch it work
in a visible window.

**Attach (opt-in, local only).** Point the tool at your own already-running
Chrome so the agent can act inside your logged-in sessions. Start Chrome with a
debug port bound to loopback:

```
# macOS example
open -na "Google Chrome" --args \
  --remote-debugging-port=9222 --user-data-dir="$HOME/.chrome-agentos"
```

`--user-data-dir` is required: since Chrome 136 the debug port is ignored on the
default profile folder. The folder is a separate Chrome profile that starts
empty; sign in there once and later starts with the same path keep the logins.
`cdp_port` is a port on the machine the **gateway** runs on, so Chrome has to
run there too (or its port has to be tunnelled there).

then set:

```toml
[browser]
cdp_port = 9222
attach_confirmed = true   # required — see below
```

Only an integer **port** is accepted (localhost only); there is no way to point
the tool at a remote or cloud CDP URL. This is deliberate — it structurally
rules out the agent (or a page it visits) redirecting the browser backend
somewhere else.

### Which tab the agent is in

In a browser you can see (attach mode, or managed with `headless = false`), the
tab the agent is working in carries a sign: `🤖 AgentOS · ` in front of its title
in the tab strip, and a green frame with the label "AgentOS is controlling this
tab" over the page. It goes up with the agent's first action and follows it to
the next page. It comes down when the turn ends or the browser is closed, and by
itself after 2 minutes without an action. You can keep clicking and typing
through it.

When the agent moves to another tab, the sign moves with it. In attach mode that
also happens when a new tab opens in that Chrome, even one you opened: the
browser engine makes it the active tab. If several chats work in one tab, the
sign stays until the last of them is done.

The sign is left out of what the agent reads (titles, snapshots) and of its
screenshots. The page's own scripts can see it. Set `tab_indicator = false` to
turn it off. It is not a Chrome tab group: only an extension can create those.

### Attach consent

Attach mode can drive whatever your Chrome is signed into — email, bank,
dashboards. Because that is a real risk, attach mode refuses to run until you
explicitly consent by setting `attach_confirmed = true`. Setting the port alone
is not enough: until you consent, the `browser` tool is hidden from the model,
`agentos doctor` reports `browser.attach.unconfirmed`, and the Browser tab of
the web console says which setting is missing. Managed headless mode needs no
confirmation.

## Actions

`browser(action, …)` dispatches on `action`:

| action | args | what it does |
| --- | --- | --- |
| `navigate` | `url` | open a URL in the current tab; returns final URL, title, and the page's interactive elements with refs |
| `snapshot` | `full`, `urls`, `selector`, `depth` (all optional) | read the page again: interactive elements by default, the whole tree with text when `full` is true, with each link's address when `urls` is true, scoped to a CSS `selector` and/or limited to `depth` levels |
| `click` | `ref` | click an element by ref |
| `type` | `ref`, `text` | type into a field (secret-guarded) |
| `fill` | `ref`, `text` | clear then set a field's value (secret-guarded) |
| `select` | `ref`, `value` | choose a `<select>` option |
| `hover` | `ref` | move the pointer over an element, for menus and tooltips that open on hover |
| `wait` | one of `condition`, `text`, `url` | wait for a selector or ref to appear or a number of milliseconds (`condition`), for text to appear on the page (`text`), or for the address to match (`url`) |
| `press` | `key` | keyboard key (Enter, Tab, …) |
| `scroll` | `direction`, `amount`, `selector` (all optional) | scroll the page, or the element `selector` names: `up`, `down`, `left` or `right` (default `down`) by `amount` pixels (default 300) |
| `back` | — | history back |
| `forward` | — | history forward |
| `reload` | — | load the current page again, by opening its address (see [Reloading](#reloading)) |
| `get_text` | `selector` (default `body`) | the text of the first element the selector (or ref) matches, bounded by `snapshot_max_chars` |
| `title` | — | the page title |
| `url` | — | the page URL |
| `batch` | `steps` | run up to 20 of the actions above in order, in one call |
| `screenshot` | — | capture the page as an image, saved in the workspace |
| `tabs` | — | list the open tabs: id (`t1`, `t2`, …), which one is active, title and URL |
| `tab_new` | `url` (optional) | open a new tab and work in it; with a `url`, navigate it |
| `tab_switch` | `tab` | work in tab `t<N>` |
| `tab_close` | `tab` (optional) | close a tab (the current one by default) |
| `eval` | `expression` | run JavaScript in the page |
| `dialog` | `dialog_action` | accept/dismiss a native alert/confirm/prompt |
| `close` | — | end this session's browser (managed) / disconnect (attach) |

`navigate`, then actions on the refs it returned, is the everyday loop. Tabs,
`eval` and `dialog` are covered below.

### What an action returns

`click`, `type`, `fill`, `select`, `hover`, `press`, `scroll`, `back`,
`forward` and `wait` answer
with what they did to the page, so the model rarely needs a separate snapshot:

- `"page": "unchanged"` — nothing in the interactive view changed; refs the
  model holds still work. This is the whole answer: a few tokens.
- `"page": "changed"` — same page; `snapshot` carries the changed lines (an
  engine delta against the view the model last saw), or the page's new
  elements when the engine re-sent them.
- `"page": "new"` — the action moved to another URL; `snapshot` carries the new
  page's elements and fresh refs.

When the delta or the new page is longer than about 2,000 characters, the
answer names the page (URL and title) and says how to look instead of inlining
it, so a click that opens a long article does not cost thousands of tokens the
model may not need. After a click, key press, select, back or forward, the answer waits
(up to 5 s) for a navigation the action started to finish before reading the
page; this needs the dialog supervisor's CDP connection, and without it a read
that races a navigation is retried once.

A `snapshot` after an action the model has not seen the effect of (an `eval`,
say) is a delta too; asked again with nothing done in between, it is the whole
view. A delta is only ever used against the exact view the model last read;
anything else (another view in between, a new browser, a page too large to
have been shown) gets the whole view.

### Waiting

`wait` takes exactly one thing to wait for:

- `condition`: a CSS selector or a ref that has to appear, or a number of
  milliseconds.
- `text`: text that has to appear anywhere on the page. The match is a
  case-sensitive substring, so `Order placed` does not match `order placed`.
- `url`: what the address has to become. Without a `*` it is a part of the
  address (`/receipt`); with one it is a glob over the whole address
  (`**/orders/*`). It is compared with the address and never opened, so the
  navigation checks do not apply to it.

`text` and `url` are for what a click starts and finishes later: a result that
loads into the page, or a redirect after a form is sent. In a `batch` they sit
between the action and the read:

```json
{"action": "batch", "steps": [
  {"action": "click", "ref": "e7"},
  {"action": "wait", "url": "**/receipt"},
  {"action": "wait", "text": "Order placed"},
  {"action": "get_text", "selector": "main"}
]}
```

A wait gives up after 25 seconds, and the error says what did not happen and
which action shows the page as it is (`snapshot`, or `url` for the address).
In managed mode a `text` wait is refused on a private address, like a read:
whether the page holds some text is its content.

### Scrolling

`scroll` with nothing else moves the page down 300 pixels. The page view lists
every interactive element whether or not it is on screen, so scrolling is not
how the agent reads a long page (`snapshot` and `get_text` are); it is for
pages that load more as they are scrolled, and for lists and panes that scroll
on their own.

- `direction`: `up`, `down`, `left` or `right`.
- `amount`: how many pixels, from 1 to 100,000. A large amount stops at the
  end, so it is also "to the bottom".
- `selector`: a CSS selector (or a ref) for the element to scroll instead of
  the page, such as a chat history or a table body.

```json
{"action": "scroll", "direction": "down", "amount": 2000, "selector": "#feed"}
```

The answer is the page view after the scroll: `page: changed` with what came
in, or `page: unchanged` when nothing new did, which is also what scrolling at
the end answers. The engine accepts any direction or amount and silently falls
back to its default, so the tool refuses a value it would not honour.

### Reloading

`reload` loads the page again by opening the address it is on. It answers like
`navigate`: the address, the title and the whole interactive view, with fresh
refs.

It does not use the browser's own reload. That repeats the request that
produced the page, and for the answer to a submitted form it sends the form
again: reloading an order confirmation would place the order a second time. A
browser asks a person before it does that; the engine does not ask. Opening
the address is a plain GET, so a form is never sent twice. When the page was
the answer to a form, what comes back is whatever the site serves for a GET of
that address.

Because it is a navigation, the address goes through the same checks as
`navigate` (allowlist, private addresses): a page the agent could not have
navigated to is not loaded again. For an address with a `#fragment` the
document is loaded without the fragment first and the fragment is then
restored, since opening the same address with its fragment only moves within
the document that is already there; that leaves two extra entries in the
tab's history, so `back` from there passes through them.

`forward` and `back` with nowhere to go succeed and answer `page: unchanged`.

### Where links go

A link in the page view is its name and a ref: `- link "Pricing" [ref=e3]`.
That is enough to click it, not to know where it leads. `snapshot` with
`urls: true` adds the address to each link's line, resolved against the page:

```
- link "Pricing" [ref=e3, url=https://example.com/pricing]
- link "Contact" [ref=e4, url=mailto:hello@example.com]
```

Use it to choose among links without opening them, to report the links a page
has, or to open one in a tab of its own with `tab_new`. It is off unless asked
for, because an address is often longer than the rest of its line: `navigate`
and the answer of an action never carry addresses. It combines with `full`,
`selector` and `depth`, and scoping it (`selector: "main"`) keeps a link-heavy
page inside `snapshot_max_chars`.

The addresses are page content like the rest of the snapshot: they come inside
the untrusted envelope, and a credential in one (a password before the `@`, a
bearer or access token) is masked like any other page text, so an address that
was masked is for reading, not for opening.

### Long pages

A view over `snapshot_max_chars` is cut on a line break, and the answer's
`note` says where it was cut and how to read the rest: `snapshot` with a
`selector` (such as `main` or `#content`) or a `depth`, or `get_text` with a
selector for prose. On link-heavy pages (a long article, a repository page) the
interactive view is still large; scoping it, or reading text, is the way in.

### Screenshots

`screenshot` captures what the page shows and saves it in the session's
workspace, under `screenshots/`:

```json
{"success": true, "action": "screenshot",
 "path": "screenshots/browser-20261229-071530-3fa2c1.png", "size_bytes": 66423,
 "note": "Saved in the workspace: the image tool can read it and publish_artifact can send it to the user."}
```

The path is relative to the workspace, so the agent's other tools take it as it
is. The browser tool does not look at the image itself:

- the `image` tool reads it with a vision model, for what the page view cannot
  say (layout, a chart, a rendered canvas, whether something is visibly broken);
- `publish_artifact` sends it to the user.

The engine first writes the image into a directory of its own on the host.
`publish_artifact` cannot send a file from there, and in a strict workspace the
`image` tool cannot read it, so the tool moves the image into the workspace and
leaves nothing behind. A context that may not write
to its workspace (workspace lockdown, a write-deny rule that covers
`screenshots/`) is refused before the page is captured. A screenshot of a
private or internal page is refused in managed mode, as before, and the frame
that marks the agent's tab is hidden while the image is taken. Screenshots are
ordinary workspace files: nothing deletes them.

With no workspace (a caller outside a session) the image stays where the engine
wrote it and the answer carries the engine's own path, inside the untrusted
envelope.

### Tabs

A session works in one tab at a time. A link that opens a new tab
(`target="_blank"`, or a script's `window.open`) moves the session into that
tab, and the page it was on stays open behind it. `back` does nothing there: a
new tab has no history. So the action's answer says when that happened:

```json
{"action": "click", "page": "new", "tab": "t2",
 "tab_note": "This is another tab; back does not leave it. The page you were on is still open in t1: tab_switch returns. tab_close closes this one."}
```

`tab_switch` with `tab: "t1"` goes back to the first page as it was left
(form input, scroll position and all). `tab_close` closes the current tab, or
the one named in `tab`, and the session carries on in the tab the browser falls
back to. `tab_new` opens a tab of the agent's own: with a `url` it is a
`navigate` in a new tab, without one the tab is blank. The browser's only tab
cannot be closed (`navigate` reuses it; `close` ends the browser).

`tab_new` with a URL, `tab_switch`, and a `tab_close` that leaves the current
tab answer like `navigate`: the tab's id, URL and title, and its interactive
elements with fresh refs. Refs belong to the tab they were read in.

Only the ids `tabs` lists (`t1`, `t2`, …) are accepted. The engine's tab labels
and CDP target ids are not.

In attach mode `tabs` shows every tab of your Chrome and `tab_switch` can move
to any of them, which the attach consent covers. `tab_close` is narrower: it
closes only tabs the session opened with `tab_new`. A tab of yours is never
closed, and neither is a tab that appeared after a click, because the tool
cannot tell that one from a tab you opened at the same moment. Use `tab_new`
when the agent should leave the page you are on alone.

### batch

`batch` takes `steps`, a list of objects with the same fields as a single call
(`{"action": "fill", "ref": "e2", "text": "…"}`), runs them in order and stops
at the first failure. It answers with how many steps completed, the output of
any read steps (`snapshot`, `get_text`, `title`, `url`, `eval`, …), the failed
step and its error, and one page view at the end when the last steps acted on
the page.

Each step is validated and run by the same code as the single action, so a
batch passes every gate a single call does. On top of that a batch:

- validates every step before running any (unknown actions or fields, a
  `batch` inside a batch, `close`, a navigation the allowlist or the SSRF check
  refuses, an `eval` the policy blocks, credential text for `type`/`fill`), and
  runs nothing if one fails;
- checks the page's address before every step, so a redirect onto a private
  address stops the batch instead of letting later steps act on that page;
- stops when a native dialog opens, and reports it;
- runs at most 20 steps and stops when its 90-second time budget is used up;
  every engine command in it is capped to what is left of that budget.

## How the agent decides to use it

You should not have to say "use the browser tool". The tool's description tells
the model to reach for it whenever you ask to open, browse, or look at a page,
name a site or a search engine ("search Google for…", "check it on x.com"), want
to watch the browser work, or need clicking, a form, or a signed-in session. An
explicit request for a browser or a named site wins over `web_search` — that
substitution is the main way this tool ends up looking absent.

The description also carries a runtime line naming which browser the session
drives, because that changes when the tool is the right choice:

- **Attached** (visible, your own browser): search engines that refuse headless
  automation answer normally, so the model is told to prefer this tool over
  `web_search` for search and browsing.
- **Headless**: Google and DuckDuckGo answer with a CAPTCHA, so the model is
  told to use `web_search` for general search and keep this tool for pages that
  need interaction or that allow automated access.

## Sessions and persistence

Each AgentOS session gets one browser session, started lazily on the first
`browser` call and reused across turns. Idle sessions are reaped after
`session_ttl_minutes`; at most `max_sessions` run at once (oldest-idle evicted).

By default a session's profile is **ephemeral** — cookies and logins do not
survive it. Set `persist_profile = true` to keep them between sessions; note that
this writes cookies and storage to disk under the AgentOS state directory.

## Security posture

The engine runs **outside** the sandbox — Chromium cannot run inside
bubblewrap/seatbelt — so these controls are enforced in AgentOS instead:

- **Environment scrub.** The engine subprocess starts from a minimal environment
  (PATH, HOME, locale, …), never the full environment. The gateway token and all
  provider API keys are unreachable from the browser process. (Lesson from a real
  Hermes incident, GHSA-m4m8-xjp4-5rmm.)
- **SSRF.** `navigate` refuses private ranges, loopback, and cloud-metadata hosts
  (`169.254.169.254`, …), and re-checks the final URL after redirects. `about:blank`
  is allowed; `file://`, `data:`, and other `about:` URLs are refused.
- **Private-page read guard.** In managed mode, a read action re-checks the live
  page URL — a JavaScript redirect onto a private address after navigation does
  not let the next snapshot exfiltrate it. The page view an action answers with
  is checked the same way, and so is the address each snapshot reports it read.
  Relaxed in attach mode (your Chrome legitimately sits on intranet pages, and
  the attach consent covers that).
- **Tabs.** A tab the session switches to, or falls back to after a close, is
  checked the same way before anything is read from it, and `tabs` withholds
  the title of a tab that sits on a private address. `tab_new` with a URL
  passes the allowlist and the SSRF check before the tab is opened. A `tab`
  value is a `t<N>` id or it is refused.
- **Untrusted envelope.** Everything the page influences — snapshots and
  deltas, `get_text`, titles and URLs, `eval` results, tab titles, dialog
  messages and console lines — is wrapped in the `<untrusted>` envelope, so page
  content can't smuggle instructions to the agent. `eval("document.body.innerText")`
  is the shortest path from a page into the transcript, so it carries the
  boundary like any other read. Console lines are reported once each, not
  repeated on every read.
- **Engine arguments.** Every value the model supplies reaches the engine as one
  argument of a fixed command line built by the tool — never through a shell,
  and never as a raw engine command. A value shaped like a command-line option
  (one token that starts with `-` and is not a number) is refused, because the
  engine would read it as an option rather than as the value. `batch` takes
  only the tool's own actions and fields.
- **Output redaction.** Snapshots, console output, and eval results are masked
  for credentials before reaching the model.
- **Secret-typing guard.** `type` and `fill` refuse text that looks like a
  credential or matches a value in the environment store.
- **Not on the cron surface.** A scheduled turn is not offered the tool unless
  your tool policy adds it for that agent (`tools.also_allow`); see
  [`scheduling.md`](../scheduling.md#tools-beyond-the-cron-baseline).
- **Domain allowlist (optional).** `allowed_domains = []` (the default) allows
  the open web. When you set a list, navigation off it is refused, and the list
  is also passed to the engine (`--allowed-domains`) so in-page JavaScript
  navigation is bounded too.

## eval and JavaScript

`eval` runs a JavaScript expression in the page and returns its value. It is
powerful: JavaScript can read `document.cookie`, storage, and form values — so
`eval` can reach things the secret-typing guard blocks for `type`/`fill`. That
tradeoff is intentional (it matches how Hermes exposes eval), mitigated by
output redaction and an **opt-in** denylist:

```toml
[browser]
restrict_evaluate = true    # block document.cookie, fetch, storage, … in eval
allow_unsafe_evaluate = false
```

`restrict_evaluate` is **off by default** because gating on primitive names
cripples ordinary DOM extraction. When on, it refuses sensitive primitives
(including obfuscated spellings like `document["coo"+"kie"]`); set
`allow_unsafe_evaluate = true` to override for a trusted page.

`eval` is SSRF-pre-scanned in **both** modes: an expression containing an
`http(s)://` literal that points at a private, loopback, or cloud-metadata
address is refused before it runs. The managed browser is not exempt — it runs
on your machine and reaches those addresses exactly as your own browser does. In
managed mode the page URL is also re-checked after the call, so an expression
that navigates somewhere private cannot return that page's content.

`file` upload and raw CDP passthrough are intentionally not exposed.

## Dialogs

Native `alert` / `confirm` / `prompt` / `beforeunload` dialogs are captured by a
CDP supervisor and surfaced as `pending_dialogs` in a snapshot or an action's
answer (a `batch` stops at the step that opened one). Respond with
`browser(action="dialog", dialog_action="accept" | "dismiss", prompt_text=…)`.
Policy for unanswered dialogs:

```toml
[browser]
dialog_policy = "must_respond"   # or auto_dismiss | auto_accept
dialog_timeout_s = 300
```

Dialog interception needs a CDP endpoint: it works in attach mode, and in
managed mode when the engine exposes its (loopback) CDP endpoint. If no endpoint
is available the browser still works; dialogs just aren't intercepted.

## Configuration reference

```toml
[browser]
enabled = true                # master switch; false hides the tool even if installed
headless = true               # managed mode; false opens a visible window
binary_path = ""              # optional; default: PATH, then npm global dirs
cdp_port = 0                  # 0 = managed. >0 = attach to your Chrome (localhost only)
attach_confirmed = false      # must be true to let the agent drive your Chrome
tab_indicator = true          # mark the tab the agent is working in (visible browsers)
allowed_domains = []          # [] = open web (SSRF still blocks private ranges)
persist_profile = false       # true = keep cookies/login between sessions (on disk)
session_ttl_minutes = 15
max_sessions = 3
snapshot_max_chars = 24000    # longer snapshots / get_text are cut, with a note on reading the rest
dialog_policy = "must_respond"  # must_respond | auto_dismiss | auto_accept
dialog_timeout_s = 300.0
restrict_evaluate = false     # true = block sensitive JS primitives in eval
allow_unsafe_evaluate = false # true = override restrict_evaluate for trusted pages
```

Every field can also be set via `AGENTOS_BROWSER_*` environment variables.

## Limitations

- **Anti-bot walls.** Managed headless Chromium is detectable, and major search
  engines block it. Verified on 2026-08-21: `google.com/search` returns a
  reCAPTCHA ("Our systems have detected unusual traffic from your computer
  network"), `duckduckgo.com` returns an image challenge, and `booking.com`
  answered a bare `502`. Sites that did work headless in the same test:
  `bing.com/search` and Wikipedia. The agent must never solve a CAPTCHA — when
  it hits one, the honest move is to report the wall and use a source that
  allows automated access, or `web_search` / `web_fetch` instead. For sites that
  need a real signed-in identity, attach mode (your own Chrome) is the intended
  path, not fingerprint evasion.
- Cloud CDP providers (Browserbase, Browser Use) are not supported.
- File upload/download and raw CDP passthrough are out of scope. The browser
  tool does not analyze a screenshot itself; the `image` tool does, on the file
  `screenshot` saves (see [Screenshots](#screenshots)).
- In-page sub-resource requests are not intercepted for SSRF in managed mode
  (only top-level navigation is).
