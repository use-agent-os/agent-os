# Run a trading agent safely on Base and Robinhood Chain

A step-by-step setup for letting an AgentOS agent trade with a small budget:
a separate wallet, tight limits, one small order, and a way to stop. For the
short answers on key custody and the default limits, read
[Does the agent hold my keys? Spending limits and local signing](keys-and-spending-limits.md)
first.

AgentOS trades on two chains only: **Base** and **Robinhood Chain**
([Chains](features/trading.md#chains)).

> Swaps move real money and cannot be undone. Nothing on this page promises a
> profit or removes the risk of loss. Fund the wallet only with what you can
> afford to lose.

## Before you start

You need a running gateway with trading enabled and a vault. `agentos trade
status` shows the swap route, the chains, the limits and the vault state. If
you have no vault yet, `agentos wallet setup` creates one; the desktop app and
a paired browser's Trading page can do the same. See
[Wallets and trading](cli.md#wallets-and-trading).

## 1. Use a separate wallet with a small budget

Create a wallet for the agent instead of importing one that holds your
savings, and fund it with a small amount only, for example $20 to $50 of test
funds. Send only what you can afford to lose.

```bash
agentos wallet create --label agent-test
agentos wallet list
agentos wallet balances <addr> --chain base
```

- One wallet in the vault is *primary* and is the default for every command.
  Pass `--wallet <addr>` to trading commands (`<addr>` is the new wallet's
  address from `agentos wallet list`), or make the new wallet primary with
  `agentos wallet primary <addr>`.
- The wallet needs the token you will spend and some ETH for gas on the chain
  you trade on.
- The daily cap is per wallet, so a batch across several wallets can spend
  one cap per wallet. A single funded wallet keeps the total easy to reason
  about. See [Guardrails](features/trading.md#guardrails).

## 2. Set tight limits

Lower the two money limits before the agent places anything. The values below
are an example of a conservative setup next to the defaults; pick numbers that
fit your own budget.

```toml
[trading]
approval_threshold_usd = 10.0        # default 100.0: agent orders above this wait for approval
daily_cap_usd = 25.0                 # default 1000.0: per wallet, agent-initiated swaps only; 0 = agent swaps off
agent_max_price_impact_pct = 5.0     # default 5.0: agent orders above this wait for approval even under the threshold
approval_ttl_seconds = 900           # default 900: unanswered approvals expire after 15 minutes
```

```bash
agentos config set trading.approval_threshold_usd 10
agentos config set trading.daily_cap_usd 25
agentos trade limits <addr>          # the limits in force and today's agent spend
```

- The gateway enforces these limits, not the model, and an agent cannot change
  any `trading.*` key.
- If you edit the config file by hand, run `agentos config reload` (or
  restart): a file edit alone does not change the trading settings of a
  running gateway.
- In the desktop app the same limits are in **Settings › Trading**
  ([Settings](desktop-app.md#settings)).

Details: [Configuration](features/trading.md#configuration) and
[How do I tighten the limits?](keys-and-spending-limits.md#how-do-i-tighten-the-limits).

## 3. Find where approvals appear

Know where a waiting order shows up before you create one. An approval that
nobody answers within `approval_ttl_seconds` expires.

| Surface | Where | Approve or reject |
| --- | --- | --- |
| Desktop app | The approvals area above the composer in **Trade**, and the **Needs you** tray. The strip next to the Chat / Trade pill shows **AWAITING** while a decision waits. | Buttons on the card (**Approve & start** for a DCA mandate, **Approve & arm** for a trigger or bracket). |
| Web UI | Docked above the composer in the chat, in the **Inbox**, and on the **Trading** page. | **Approve** and **Reject** on a paired browser; Approve asks for the passkey. On any other connection the card says to decide in the desktop app. |
| Terminal | `agentos trade orders --status awaiting_approval` | `agentos trade approve <id>` / `agentos trade reject <id>`; for proposals `agentos trade dca approve <id>`, `agentos trade trigger approve <id>`, `agentos trade bracket approve <id>` (each has a matching `reject`). |

The agent cannot approve for you: these commands are owner-only and fail
inside an agent turn. Sources:
[Chat and Trade](desktop-app.md#chat-and-trade),
[what needs you](desktop-app.md#runtime-status-and-what-needs-you),
[Approvals](web-ui.md#approvals),
[Attention inbox](web-ui.md#attention-inbox),
[Wallets and trading](cli.md#wallets-and-trading).

## 4. Try one small order

Start with a DCA mandate of $5 per buy and a hard cap. A DCA mandate is a
recurring buy the engine runs by itself; the cap and the schedule are enforced
by the engine on every buy.

Ask the agent in chat, for example *"DCA $5 into ETH every day on Base, max
$20"*. The agent runs the command below and the mandate is created as
`awaiting_approval`. Nothing is bought until you approve it
(**Approve & start**), and the proposal expires after 24 hours without a
decision.

```bash
agentos trade dca create ETH --usd 5 --every 1d --cap 20 --chain base --wallet agent-test
agentos trade dca list
agentos trade dca show <id>
```

- If you run `dca create` yourself from your own terminal, the mandate is
  yours and becomes `active` at once, with no approval step.
- With the default `--start now` the first buy fires shortly after the mandate
  becomes active.
- Each buy counts toward the daily cap. It does not go through
  `approval_threshold_usd`, because you approved the mandate with its size. A
  buy over the price-impact ceiling still waits for approval.
- `--quote` defaults to the chain's USDC. On Robinhood Chain, which has no
  canonical USDC, `--quote` is required.

Then try one small swap through the agent, for example *"Swap 5 USDC to ETH on
Base"*. With the example limits above, a $5 agent swap is under the $10
threshold and runs on its own; ask for more than $10 and it waits for you.
From your own terminal, `--as-agent` applies the agent's rules to your
command so you can see them work:

```bash
agentos trade quote --chain base --in USDC --out ETH --amount 5 --wallet <addr>
agentos trade swap  --chain base --in USDC --out ETH --amount 5 --wallet <addr> --as-agent --wait
```

Without `--as-agent`, a swap you place yourself is your own decision: it never
queues and does not count toward the agent's cap. On Robinhood Chain size
with `--amount` (`--usd` may be refused with `trading.unpriced`) and use a
token address that the token search marks as verified. Sources:
[DCA](dca.md#cli), [Lifecycle](dca.md#lifecycle),
[Swap provider](features/trading.md#swap-provider).

## 5. Know which actions wait for approval

| Action | Waits for approval? |
| --- | --- |
| Agent swap at or under `approval_threshold_usd`, inside the daily cap, with price impact at or under 5% or worth $1 or less | No. It runs on its own. |
| Agent swap above `approval_threshold_usd` | Yes. |
| Agent swap above $1 (`agent_price_impact_floor_usd`) with price impact above 5%, or of any amount with no usable price | Yes, even under the threshold. |
| Agent swap of $1 or less | It skips the price-impact check. The threshold and the daily cap still apply. |
| Agent swap that would pass `daily_cap_usd`, or any agent swap with the cap at `0` | No. It is rejected outright, not queued. |
| Agent swap asking for more than 5% slippage | No. It is refused; nothing is queued. |
| Agent send or bridge | Yes, always. It also counts toward the daily cap. |
| LP write (collect, remove, add) | Yes, always, from the agent and from you. |
| DCA mandate, price trigger or bracket proposed by the agent | Yes, once. The proposal expires after 24 hours. |
| A buy or fire of a DCA mandate, trigger or bracket you approved | Not for its size. The daily cap and the price-impact ceiling still apply. |
| Your own swap or bridge from the app or the CLI | No. It runs at once and does not count toward the agent's cap. |

Sources: [Guardrails](features/trading.md#guardrails),
[Policy](bridge.md#policy), [LP writes](lp-write.md),
[Price triggers](triggers.md#lifecycle), [Brackets](brackets.md#lifecycle),
and the checks themselves in
[`guardrails.py`](https://github.com/use-agent-os/agent-os/blob/main/src/agentos/trading/guardrails.py).

## 6. Know how to stop

From the narrowest stop to the widest:

1. **Reject what is waiting.** `agentos trade reject <id>`, or **Reject** on
   the card.
2. **Pause or stop one automation.** Pause can be resumed; stop is final and
   also rejects that automation's orders still waiting for approval.

   ```bash
   agentos trade dca pause <id>        # or: resume <id>, stop <id>
   agentos trade trigger stop <id>
   agentos trade bracket stop <id>
   ```

3. **Switch agent swaps off.** `agentos config set trading.daily_cap_usd 0`.
   With the cap at 0 every agent swap is rejected.
4. **Lock the vault.** `agentos wallet lock`. Nothing signs while the lock
   holds: agent swaps fail with `wallet.locked`, due DCA buys and armed
   triggers wait, and approving an order is refused. The lock holds across
   gateway restarts until you unlock with the vault password
   (`agentos wallet unlock`).
5. **Turn trading off.** `enabled = false` in `[trading]`, or the on/off
   switch at the top of **Settings › Trading** in the desktop app. The engine
   then refuses to sign (`trading.disabled`), and no DCA buy runs and no
   trigger is checked until you switch it back on.

Stopping the agent does not undo a transaction that is already confirmed. To
see and remove token allowances a wallet has granted, use
`agentos trade allowances` and `agentos trade revoke`. Sources:
[Security model](features/trading.md#security-model),
[Lifecycle](dca.md#lifecycle),
[Wallets and trading](cli.md#wallets-and-trading).

## 7. Check the results

Read what happened from the engine's ledger, not from the agent's summary.

```bash
agentos trade orders --wallet <addr>      # every order and its status
agentos trade history --wallet <addr>     # deposits, withdrawals, swaps, approvals and gas
agentos trade portfolio --wallet <addr>   # holdings, cost basis, realized and unrealized PnL
agentos trade limits <addr>               # today's agent spend against the cap
```

- The ledger records cost basis, realized PnL (oldest lots sold first) and
  unrealized PnL; gas is booked per entry and shown separately in totals. See
  [Ledger and PnL](features/trading.md#ledger-and-pnl).
- The Web UI's **Trading** page shows the same engine: holdings, orders,
  automations and the ledger history with PnL
  ([Main Areas](web-ui.md#main-areas)). The desktop app's **Trade** mode shows
  wallets, holdings, orders, history and allowances.
- A DCA mandate's card shows spent of cap, the average buy price against the
  price now, and each run with its outcome.

Keep amounts small and the daily cap low while you learn how the agent
behaves.

## Related

- [Does the agent hold my keys? Spending limits and local signing](keys-and-spending-limits.md) -
  key custody, local signing and the default limits in question-and-answer
  form.
- [Wallets and Trading](features/trading.md) - the engine, the vault, the
  guardrails and the ledger.
- [DCA mandates](dca.md), [Price triggers](triggers.md),
  [Brackets](brackets.md), [Bridge](bridge.md) - each automation in full.
- [Stock Token markets](markets.md) - the pools a Robinhood Chain Stock Token
  trades in.

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
