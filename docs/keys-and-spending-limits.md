# Does the agent hold my keys? Spending limits and local signing

Short answers about who holds the wallet keys in AgentOS, where transactions
are signed, and which limits apply to what the agent spends. Each answer links
to the page that documents it in full. For a step-by-step setup, see
[Run a trading agent safely on Base and Robinhood Chain](safe-trading-agent.md).

> Swaps move real money and cannot be undone. The limits below bound what the
> agent may do on its own; they do not protect you from a bad trade.

## Who holds my wallet keys?

You do, on your own machine. Wallet keys live in an encrypted vault that the
AgentOS gateway keeps locally, and no hosted service holds them.

- **The vault.** Keys are standard Ethereum keystore v3 files, all encrypted
  with one vault password. See
  [Security model](features/trading.md#security-model).
- **Unlock modes.** With `unlock_mode = "auto"` (the default) the vault
  password is stored sealed on disk, under a key kept outside the state
  directory, so the gateway can unlock at first use and sign unattended. With
  `"manual"` nothing is stored: you unlock once per gateway session and the
  keys live only in the gateway's memory.
- **Where the sealing key lives.** A gateway the macOS desktop app starts gets
  that key from the app, which keeps it in the macOS keychain. A gateway you
  start from a terminal keeps it in an owner-only file, which any process
  running as you can read. See [Settings](desktop-app.md#settings) and
  [Wallets and trading](cli.md#wallets-and-trading).
- **The AgentOS DEX holds no key.** The swap and bridge service returns
  unsigned calldata. It neither signs nor broadcasts, so reading it cannot
  move funds. See [Swap provider](features/trading.md#swap-provider) and
  [Bridge](bridge.md).
- **The agent cannot read the vault.** The vault directory is a sensitive path
  for the agent's file and shell tools, and exporting a key always asks for
  the vault password. The agent trades through the gateway, which is the only
  thing that needs the keys.

## Where are transactions signed?

Locally, by the trading engine inside your gateway. The engine builds the
transaction, signs it with the vault key and broadcasts it.

- **Transactions only.** For a swap the engine signs transactions, never
  typed data (no Permit2 signatures). See
  [What it does](features/trading.md#what-it-does).
- **Exact approvals.** A token approval is always for exactly the order's
  amount, never unlimited. See
  [Swap provider](features/trading.md#swap-provider).
- **Checked before signing.** The engine checks balances, simulates the
  transaction, and refuses a quote whose approval spender or swap target is
  not a contract it pins.
- **Only with an authority behind it.** The engine signs only when one of
  these stands behind the order: your approval of that order, your approval of
  the DCA mandate, trigger or bracket that made it, the agent guardrails (an
  agent order under the threshold and inside the cap), or your own order.
  Anything else is refused and not signed. See
  [Security model](features/trading.md#security-model).

## What are the default spending limits?

By default an agent order above $100 waits for your approval, and an agent may
spend at most $1,000 per wallet per day. The gateway enforces these limits in
code; the model cannot change or skip them.

| Key | Default | What it does |
| --- | --- | --- |
| `approval_threshold_usd` | `100.0` | An order the agent places above this waits for approval. |
| `daily_cap_usd` | `1000.0` | Per wallet, per local calendar day, agent-initiated swaps only. An order over the cap is rejected, not queued. `0` switches agent swaps off; there is no "unlimited" value. |
| `agent_max_price_impact_pct` | `5.0` | An agent order above $1 (`agent_price_impact_floor_usd`) and above this price impact waits for approval even under the threshold. |
| `approval_ttl_seconds` | `900` | An approval nobody answers within 15 minutes expires. |

```toml
[trading]
approval_threshold_usd = 100.0       # agent orders above this wait for approval
daily_cap_usd = 1000.0               # per wallet, agent-initiated swaps only; 0 = agent swaps off
approval_ttl_seconds = 900           # unanswered approvals expire
agent_max_price_impact_pct = 5.0     # agent orders above $1 and above this wait for approval even under the threshold
```

Why the model cannot override them:

- The gateway, not the client, decides whether a connection is the agent. An
  agent-bound connection is treated as the agent whatever it declares. See
  [Who is the agent?](features/trading.md#who-is-the-agent).
- The limit checks are plain functions that read numbers, not prompt text
  ([`guardrails.py`](https://github.com/use-agent-os/agent-os/blob/main/src/agentos/trading/guardrails.py)).
- An agent cannot write any `trading.*` config key, approve an order, or
  unlock the vault: those calls are owner-only.

Orders you place yourself from the app or the CLI are your own decision: they
never queue and do not count toward the agent's cap. The full table, with two
more limits (a slippage ceiling and a floor under which the price-impact check
is skipped), is in [Guardrails](features/trading.md#guardrails); every key is
in [Configuration](features/trading.md#configuration).

## When does an order wait for my approval?

An order waits when the agent places it in a chat turn or in a mission above
$100, when it is above $1 (`agent_price_impact_floor_usd`) and its price
impact is above 5%, and always for agent bridges and for liquidity (LP)
writes. A DCA mandate, price trigger or bracket the agent proposes waits for
you once.

| Action | What happens |
| --- | --- |
| Agent swap in a chat turn or in a mission above `approval_threshold_usd` ($100): every agent order that is not a DCA, trigger or bracket fire | Waits for approval. |
| Agent swap above $1 (`agent_price_impact_floor_usd`) with price impact above 5%, or of any amount with no usable price | Waits for approval, even under the threshold. |
| Agent swap of $1 or less | Skips the price-impact check. The threshold and the daily cap still apply. |
| Agent swap that would pass the daily cap | Rejected outright, not queued. |
| Agent bridge | Always waits, whatever the amount, and counts toward the daily cap. See [Policy](bridge.md#policy). |
| LP write (collect, remove, add) | Always waits, from the agent and from you. See [LP writes](lp-write.md). |
| DCA mandate, price trigger or bracket proposed by the agent | Waits for your approval once. The proposal expires after 24 hours without a decision. See [DCA](dca.md#lifecycle), [Price triggers](triggers.md#lifecycle), [Brackets](brackets.md#lifecycle). |
| A buy or fire of a DCA mandate, trigger or bracket you approved | Does not go through the $100 threshold: you approved it with its size, and only you can change it. The daily cap and the price-impact ceiling still apply, so one of these can still wait or be skipped. |

Where you approve:

- **Desktop app.** Pending orders and proposals sit in the approvals area
  above the composer in Trade, and in **Needs you**. See
  [Chat and Trade](desktop-app.md#chat-and-trade) and
  [what needs you](desktop-app.md#runtime-status-and-what-needs-you).
- **Web UI.** The request is on the composer's panel in the chat and is listed
  in the Inbox and on the Trading page. **Approve** and **Reject** work on a
  paired browser, where Approve asks for the passkey; on any other connection
  the card says to decide in the desktop app. See
  [Approvals](web-ui.md#approvals) and
  [Attention inbox](web-ui.md#attention-inbox).
- **Terminal.** `agentos trade approve <id>` or `agentos trade reject <id>`
  for an order, and `agentos trade dca approve <id>`,
  `agentos trade trigger approve <id>` or `agentos trade bracket approve <id>`
  for a proposal. See [Wallets and trading](cli.md#wallets-and-trading).

The agent cannot approve its own order: `agentos trade approve` fails inside
an agent turn. Approving re-quotes the order; if the price moved more than
twice the slippage, it goes back to waiting for you instead of executing.

## What happens if the vault is locked?

Nothing is signed. Agent swaps fail with `wallet.locked`, due DCA buys and
armed triggers wait for the unlock (they do not fail or auto-pause, and alerts
still ring), and approving an order is refused with the order left waiting.

A lock you set with `agentos wallet lock` holds in both unlock modes and
across gateway restarts, until you unlock with the vault password. Approving
or creating a DCA mandate, trigger or bracket also needs an unlocked vault.
See [Security model](features/trading.md#security-model).

## What happens if an approval expires?

The order is marked `expired`, nothing is signed, and the agent is told. An
order expires when nobody answers within `approval_ttl_seconds` (15 minutes by
default).

- A proposed DCA mandate, trigger or bracket has its own, longer window: it
  expires 24 hours after creation.
- A DCA buy that waited for approval and expired is recorded as an `expired`
  run. See [Lifecycle](dca.md#lifecycle).
- A trigger whose order waited and expired is paused. It does not re-arm by
  itself. See [Lifecycle](triggers.md#lifecycle).

## How do I tighten the limits?

Lower the values in the `[trading]` section of your config, for example a
smaller `approval_threshold_usd` and `daily_cap_usd`. Only you can change
them; a config write of any `trading.*` key from an agent is refused.

```bash
agentos config set trading.approval_threshold_usd 25
agentos config set trading.daily_cap_usd 100
agentos trade limits        # the limits in force and today's agent spend
```

- Every `[trading]` key is also an environment variable with the
  `AGENTOS_TRADING_` prefix, for example `AGENTOS_TRADING_DAILY_CAP_USD=250`.
- In the desktop app, **Settings › Trading** holds the ask-me-above amount,
  the daily cap and the approval timeout. See
  [Settings](desktop-app.md#settings).
- An edit of the config file itself does not change the trading settings of a
  running gateway until you run `agentos config reload` or restart it.
- Set `daily_cap_usd = 0` to switch agent swaps off.
- Set `unlock_mode = "manual"` if the vault should never store its password.
- A DCA mandate carries its own limits (`--cap`, `--runs`, `--max-price`),
  which the engine enforces on every buy. See [DCA](dca.md#cli).

See [Configuration](features/trading.md#configuration) for every key, and
[Run a trading agent safely on Base and Robinhood Chain](safe-trading-agent.md)
for a worked setup with small amounts.

## Related

- [Wallets and Trading](features/trading.md) - the engine, the vault, the
  guardrails and the ledger.
- [Agentic Trading](features/agentic-trading.md) - trading connections,
  bundled skills and their safety model.
- [Approvals and Permissions](approvals-and-permissions.md) - permission modes
  and approval prompts for the agent's other tools.
- [AgentOS vs OpenClaw vs Hermes](agentos-vs-openclaw-vs-hermes.md) - how the
  key custody and limits compare.
- [Stock Token markets](markets.md) - the tokens and pools that trade against
  a Stock Token on Robinhood Chain.

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
