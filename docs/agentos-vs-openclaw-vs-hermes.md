# AgentOS vs OpenClaw vs Hermes: which agent for trading?

AgentOS is built for onchain trading: keys stay in a local encrypted vault and the gateway enforces limits. The page says when OpenClaw or Hermes fits better.

This page compares AgentOS with two other open-source, self-hosted agents:
OpenClaw and Hermes Agent. AgentOS is built for trading: it swaps, bridges, DCAs
and sets stop-losses onchain, with your keys on your own machine and limits the
gateway enforces. The table starts with those trading rows. The page also says
when you should pick one of the others instead. A cell marked `not verified`
means we could not confirm the claim in the vendor's public docs, and we did not
guess.

Sources read on 03/12/2026. AgentOS release compared: `2026.12.3`. The OpenClaw
and Hermes docs change quickly, so check the linked source before relying on a row.

## What each one is

- AgentOS is an open-source AI agent that trades for you. It swaps, bridges, DCAs, and sets stop-losses onchain through the AgentOS DEX, with your keys in an encrypted vault on your own machine and guardrails on every order. Repo: <https://github.com/use-agent-os/agent-os>.
- **OpenClaw** is a self-hosted gateway you run on your own machine or server,
  MIT licensed. Repo: <https://github.com/openclaw/openclaw>. Docs:
  <https://docs.openclaw.ai/>.
- **Hermes Agent** is an agent from Nous Research that runs on your machine, a
  VPS, or serverless infrastructure, MIT licensed. Repo:
  <https://github.com/NousResearch/hermes-agent>. Docs:
  <https://hermes-agent.nousresearch.com/docs>.

## Side-by-side

| Topic | AgentOS | OpenClaw | Hermes Agent | Source |
| --- | --- | --- | --- | --- |
| On-chain trading layer | Built in: swaps on Base and Robinhood Chain, bridge between them, DCA, price triggers, TP/SL brackets, Uniswap V4 LP, cost basis and PnL ledger, with gateway-level guardrails. | Not found in the official feature list. Third-party plugins or skills may exist; their quality and protections are `not verified`. | Not found in the official feature list. Available through plugins, for example `metamask-wallet` (MetaMask holds the keys; two approval gates). | AgentOS: [`README.md`](../README.md), [`features/agentic-trading.md`](features/agentic-trading.md). OpenClaw: [features](https://docs.openclaw.ai/concepts/features). Hermes: [metamask-wallet](https://hermes-agent.nousresearch.com/marketplace/metamask-wallet) |
| Hard limits on money | Yes, enforced by the gateway, not the model. Defaults: a trade the agent places in chat over $100 waits for approval (orders from automations such as DCA, price triggers and brackets do not go through that threshold); over $1,000 per day per wallet is rejected; price impact over 5% waits for approval; agent-proposed bridges and LP changes always wait. | `not verified`. The docs describe tool policy, `exec` approvals and sandboxing (off by default); no spending limit for on-chain orders was found. | `not verified`. The docs describe `approvals.mode` for dangerous shell commands. A rolling 24h outflow limit appears only in a third-party plugin (`metamask-wallet`) in the docs we read. | AgentOS: [`approvals-and-permissions.md`](approvals-and-permissions.md). OpenClaw: [security](https://docs.openclaw.ai/gateway/security), [sandboxing](https://docs.openclaw.ai/gateway/sandboxing). Hermes: [security](https://hermes-agent.nousresearch.com/docs/user-guide/security), [metamask-wallet](https://hermes-agent.nousresearch.com/marketplace/metamask-wallet) |
| Where keys live | On your machine, per your configuration; no intermediary holds them. Wallet keys are in a password-encrypted vault; since `2026.11.28` the vault unlock key on macOS is in the Keychain. The AgentOS DEX returns unsigned calldata, signing is local, and the service holds no key and does not broadcast. | In `~/.openclaw/`: `openclaw.json`, `credentials/**`, `state/openclaw.sqlite` (including MCP OAuth tokens). Native crypto wallet in the docs read: none found. Wallet custody: `not verified`. | In `~/.hermes/`: `.env` (API keys, bot tokens) and `auth.json` (OAuth credentials). Native crypto wallet in the docs read: none found; wallets come via plugins such as `metamask-wallet`. Default protection: `not verified`. | AgentOS: [`approvals-and-permissions.md`](approvals-and-permissions.md). OpenClaw: [secrets and storage](https://docs.openclaw.ai/gateway/security/secrets-and-storage). Hermes: [configuration](https://hermes-agent.nousresearch.com/docs/user-guide/configuration), [metamask-wallet](https://hermes-agent.nousresearch.com/marketplace/metamask-wallet) |
| Approvals for other actions | Yes: three permission modes (`ask`, `auto`, `bypass`); input from the web, files, other agents or scheduled jobs waits for approval. | Yes: tool allow/deny, exec approval, `openclaw security audit`. | Yes: three approval modes for dangerous commands; `approvers` and `approvers_only`. | AgentOS: [`approvals-and-permissions.md`](approvals-and-permissions.md). OpenClaw: [security](https://docs.openclaw.ai/gateway/security). Hermes: [security](https://hermes-agent.nousresearch.com/docs/user-guide/security) |
| Models and routing | Bring your own key, 20+ providers. Pilot Router: a local classifier sorts each message into four tiers (`c0` to `c3`) and picks the cheapest model that fits. | Primary model plus fallbacks, and `agents.defaults.utilityModel` for cheaper side tasks. A local per-message router: `not verified`. | Main model plus auxiliary models for side jobs (context compression, vision, approval scoring). A local per-message router: `not verified`. | AgentOS: [`features/agentos-router.md`](features/agentos-router.md), [`providers-and-models.md`](providers-and-models.md). OpenClaw: [models](https://docs.openclaw.ai/concepts/models). Hermes: [configuring models](https://hermes-agent.nousresearch.com/docs/user-guide/configuring-models) |
| Model cost | You pay the provider you choose (bring your own key). The product charges 20 bps on swaps and 5 bps on bridges, shown in the quote. | You pay the provider you choose. The docs state there is no paid OpenClaw tier. | You pay the provider you choose. Nous Portal offers a bundle subscription, with a subscriber discount (`not verified`: the exact figure is not linked on this page). | AgentOS: [`README.md`](../README.md). OpenClaw: [models](https://docs.openclaw.ai/concepts/models). Hermes: [configuring models](https://hermes-agent.nousresearch.com/docs/user-guide/configuring-models) |
| Where it runs | Gateway on your machine (local-first). You can also run the gateway in a container on a server and use the desktop app, Web UI or CLI from your machine. | Self-hosted gateway on your machine or a server; no hosted service in between. | Your machine, a VPS, or serverless. Six terminal backends: local, Docker, SSH, Daytona, Modal, Vercel Sandbox. | AgentOS: [`container-gateway.md`](container-gateway.md). OpenClaw: [docs](https://docs.openclaw.ai/). Hermes: [docs](https://hermes-agent.nousresearch.com/docs) |
| License | Apache-2.0 | MIT (OpenClaw Foundation) | MIT (Nous Research) | AgentOS: [`LICENSE`](../LICENSE). OpenClaw: [LICENSE](https://raw.githubusercontent.com/openclaw/openclaw/main/LICENSE). Hermes: [LICENSE](https://raw.githubusercontent.com/NousResearch/hermes-agent/main/LICENSE) |
| MCP client | Yes (`[[mcp.servers]]` or Settings > MCP, including OAuth over Streamable HTTP). | Yes (`mcp.servers`, or Settings > MCP). | Yes, with per-server tool filtering. | AgentOS: [`mcp.md`](mcp.md). OpenClaw: [MCP](https://docs.openclaw.ai/tools/mcp). Hermes: [MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp) |
| MCP server | Yes: `agentos mcp-server run`. | Yes: `openclaw mcp serve`. | Yes, via the official plugin `hermes plugins install mcp-serve`. | AgentOS: [`mcp-server.md`](mcp-server.md). OpenClaw: [MCP](https://docs.openclaw.ai/tools/mcp). Hermes: [MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp) |
| Skills | 50+ skills, loaded only when a task needs them. | `SKILL.md` skills with 7 load-priority levels; plugins and ClawHub for distribution. | Skills loaded on demand, compatible with the `agentskills.io` open standard; Skills Hub and Marketplace; the agent can create and edit its own skills. | AgentOS: [`features/skills.md`](features/skills.md). OpenClaw: [skills](https://docs.openclaw.ai/tools/skills). Hermes: [skills](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills) |
| macOS | Signed and notarized `.dmg`, Apple silicon and Intel, macOS 13+. | macOS app and menu bar companion. | Desktop bundle for Apple Silicon (macOS 13+); Intel Mac uses `install.sh`. | AgentOS: [`install.md`](install.md). OpenClaw: [features](https://docs.openclaw.ai/concepts/features). Hermes: [platform support](https://hermes-agent.nousresearch.com/docs/getting-started/platform-support) |
| Windows | Portable `.zip`, no Python needed. Unsigned, so SmartScreen warns. | Windows Hub and a Scheduled Task for the gateway service. | Desktop MSIX/Store (Windows 11 22H2+); older Windows uses `install.ps1` or WSL2. | AgentOS: [`install.md`](install.md). OpenClaw: [getting started](https://docs.openclaw.ai/start/getting-started). Hermes: [platform support](https://hermes-agent.nousresearch.com/docs/getting-started/platform-support) |
| Linux | Via `uv` or Docker. | systemd user unit. | `install.sh`, Docker, Nix/NixOS; Android/Termux best effort. | AgentOS: [`install.md`](install.md). OpenClaw: [getting started](https://docs.openclaw.ai/start/getting-started). Hermes: [platform support](https://hermes-agent.nousresearch.com/docs/getting-started/platform-support) |
| Install | macOS: `.dmg`. Terminal: `uv tool install --python 3.12 "use-agent-os[recommended]"`, then `agentos onboard` and `agentos gateway run`. | `curl -fsSL https://openclaw.ai/install.sh \| bash`, then `openclaw onboard`. Needs Node 24.16+ (24.x) or 26.1+ per its getting-started page, and a Claude Code or Codex CLI login or an API key; check the source for current versions. | `curl -fsSL https://hermes-agent.nousresearch.com/install.sh \| bash`, then `hermes setup`. | AgentOS: [`install.md`](install.md). OpenClaw: [getting started](https://docs.openclaw.ai/start/getting-started). Hermes: [docs](https://hermes-agent.nousresearch.com/docs) |
| Hosted option | None; you run it. | None; self-hosted. | Not required; serverless backends and Nous Portal are separate external services. | AgentOS: [`container-gateway.md`](container-gateway.md). OpenClaw: [getting started](https://docs.openclaw.ai/start/getting-started). Hermes: [docs](https://hermes-agent.nousresearch.com/docs) |

## Sources

Sources read on 03/12/2026. Each table row also lists its own sources in the last column. Full list:

- AgentOS: [`README.md`](../README.md), [`container-gateway.md`](container-gateway.md),
  [`providers-and-models.md`](providers-and-models.md),
  [`features/agentos-router.md`](features/agentos-router.md),
  [`approvals-and-permissions.md`](approvals-and-permissions.md),
  [`mcp.md`](mcp.md), [`mcp-server.md`](mcp-server.md),
  [`features/skills.md`](features/skills.md), [`install.md`](install.md).
- OpenClaw: <https://docs.openclaw.ai/>, <https://docs.openclaw.ai/concepts/models>,
  <https://docs.openclaw.ai/concepts/features>,
  <https://docs.openclaw.ai/gateway/security>,
  <https://docs.openclaw.ai/gateway/security/secrets-and-storage>,
  <https://docs.openclaw.ai/gateway/sandboxing>,
  <https://docs.openclaw.ai/tools/mcp>, <https://docs.openclaw.ai/tools/skills>,
  <https://docs.openclaw.ai/start/getting-started>,
  <https://raw.githubusercontent.com/openclaw/openclaw/main/LICENSE>.
- Hermes Agent: <https://hermes-agent.nousresearch.com/docs>,
  <https://hermes-agent.nousresearch.com/docs/user-guide/configuring-models>,
  <https://hermes-agent.nousresearch.com/docs/user-guide/configuration>,
  <https://hermes-agent.nousresearch.com/docs/user-guide/security>,
  <https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp>,
  <https://hermes-agent.nousresearch.com/docs/user-guide/features/skills>,
  <https://hermes-agent.nousresearch.com/docs/getting-started/platform-support>,
  <https://hermes-agent.nousresearch.com/marketplace/metamask-wallet>,
  <https://raw.githubusercontent.com/NousResearch/hermes-agent/main/LICENSE>.

## When to choose OpenClaw or Hermes instead

1. **You need one agent answering in many messaging apps at once.** OpenClaw
   lists official plugin channels including WhatsApp, Signal, iMessage, Teams,
   Matrix, Zalo, LINE, IRC, Nostr, Twitch and SMS on one Gateway
   ([source](https://docs.openclaw.ai/concepts/features)). AgentOS covers the
   Mac app, Web UI, CLI, Telegram, Slack, Discord and Email.
2. **You want the agent off your laptop, including serverless.** Hermes has six
   terminal backends (local, Docker, SSH, Daytona, Modal, Vercel Sandbox) and
   runs on a small VPS ([source](https://hermes-agent.nousresearch.com/docs)).
3. **You want an agent that learns skills from use.** Hermes has a closed
   learning loop: it creates and improves skills while you use it, and follows
   the `agentskills.io` standard
   ([source](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills)).
4. **You already have a skill or plugin ecosystem and want a thin gateway.**
   OpenClaw has ClawHub and a plugin SDK
   ([source](https://docs.openclaw.ai/tools)); Hermes has a Skills Hub and
   Marketplace.
5. **You do not trade crypto and do not want a wallet and trading layer.** For
   code, research, email, calendar or home automation, the narrower scope of
   OpenClaw or Hermes means less surface to learn.

## Where AgentOS is stronger

- **Built for trading.** Swaps and bridges between Base and Robinhood Chain,
  DCA, price triggers, TP/SL brackets, Uniswap V4 LP, and a cost basis and PnL
  ledger are built in (see [`features/agentic-trading.md`](features/agentic-trading.md)).
  OpenClaw and Hermes do not list a trading layer in their official features.
- **Limits the model cannot override.** Trading limits are enforced by the
  gateway, not by the model, with defaults you can read in
  [`approvals-and-permissions.md`](approvals-and-permissions.md).
- **Your keys stay on your machine.** Signing happens locally, in an encrypted
  vault; the AgentOS DEX returns unsigned calldata and holds no key.
- **Cheaper turns.** Pilot Router classifies each message locally and routes easy
  turns to cheaper models; run `agentos cost savings` to see your own numbers.
- **A signed and notarized macOS app** that installs the engine and updates itself.

## What trading costs

AgentOS charges 20 bps on swaps and 5 bps on bridges, shown in the quote before
you confirm ([`../README.md`](../README.md)). Beyond that you pay the model
provider you choose, with your own key. OpenClaw and Hermes have no built-in
trading layer, so they have no trading fee to compare.

## Where AgentOS is weaker

| Weakness | Detail |
| --- | --- |
| Unsigned Windows build | The Windows portable `.zip` is not signed, so SmartScreen shows a warning. See [`install.md`](install.md#windows-portable-no-python). |
| No Windows OS sandbox | OS sandboxing exists on Linux (Bubblewrap) and macOS (Seatbelt), not on Windows. So do not read AgentOS as sandboxed on every OS. |
| Fewer channels | WhatsApp and Signal are not native AgentOS channels; the migrator only detects them. See [`../MIGRATION.md`](../MIGRATION.md). |

## Switching later

Coming from OpenClaw? Follow [`migrate-from-openclaw.md`](migrate-from-openclaw.md).
Coming from Hermes Agent? Follow [`migrate-from-hermes.md`](migrate-from-hermes.md).
The full conflict reference is in [`../MIGRATION.md`](../MIGRATION.md).

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
