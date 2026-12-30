<p align="center">
  <img src="../assets/agentos-long-logo.png" alt="AgentOS logo" width="380">
</p>

# AgentOS Documentation

This directory is the user-facing product documentation set. It complements the
root release README with task-oriented guides.

For repository work, see the [contributor guide](../CONTRIBUTING.md) and
[development guides by task](../AGENTS.md#task-routing).

## Read First

1. [`quickstart.md`](quickstart.md) - install, configure, run, and open the Web UI.
   First job after install: [`first-job-telegram.md`](first-job-telegram.md).
2. [`use-cases.md`](use-cases.md) - task-oriented recipes for common goals.
3. [`gateway.md`](gateway.md) - gateway lifecycle, host/port, safety, and status.
4. [`configuration.md`](configuration.md) - provider, router, search, channel,
   memory, and permission configuration.
5. [`cli.md`](cli.md) - command groups and common CLI workflows.
6. [`web-ui.md`](web-ui.md) - local control console and chat UI.
7. [`desktop-app.md`](desktop-app.md) - the macOS app: install, Chat and
   Trade, run modes, sidebar multi-select, notifications, and updates.
8. [`sessions.md`](sessions.md) - session continuity, export, resume, abort,
   cleanup, and projects (session groups with shared knowledge).
9. [`agentos-vs-openclaw-vs-hermes.md`](agentos-vs-openclaw-vs-hermes.md) - how
   AgentOS compares with OpenClaw and Hermes Agent, with trading first and
   where each wins.
10. [`keys-and-spending-limits.md`](keys-and-spending-limits.md) - who holds
    the wallet keys, where transactions are signed, the default spending
    limits, and when an order waits for your approval.
11. [`migrate-from-openclaw.md`](migrate-from-openclaw.md) - move an existing
    OpenClaw home into AgentOS.
12. [`migrate-from-hermes.md`](migrate-from-hermes.md) - move an existing
    Hermes Agent home into AgentOS.
13. [`glossary.md`](glossary.md) - user-facing terminology.

## Feature Guides

- [`features.md`](features.md) - capability catalog.
- [`features/agentic-trading.md`](features/agentic-trading.md) - trading
  connections, bundled trading skills, and the safety model.
- [`features/trading.md`](features/trading.md) - engine-held wallets, swaps
  on Base and Robinhood Chain through the AgentOS DEX, ledger/PnL, and agent
  guardrails. Contracts: [`lp-cards.md`](lp-cards.md) and
  [`lp-write.md`](lp-write.md) (Uniswap V4 cards and writes),
  [`lp-book.md`](lp-book.md) (every LP position across Uniswap, Aero and
  Aerodrome), [`bridge.md`](bridge.md) (Base ⇄ Robinhood Chain through the
  AgentOS DEX), [`dca.md`](dca.md) (DCA mandates).
- [`triggers.md`](triggers.md) - price triggers: conditional orders
  (`below`, `above`, `trail`) the trading engine watches and fires itself.
- [`brackets.md`](brackets.md) - brackets: take-profit + stop-loss on one
  position, one leg cancels the other (OCO).
- [`markets.md`](markets.md) - every pool a Robinhood Chain Stock Token
  trades in, including memecoins quoted in the stock.
- [`safe-trading-agent.md`](safe-trading-agent.md) - step-by-step: a separate
  wallet with a small budget, tight limits, a first small order, what waits
  for approval, and how to stop.
- [`features/agentos-router.md`](features/agentos-router.md) - model routing.
- [`features/router-and-prompt-cache.md`](features/router-and-prompt-cache.md) -
  how routing keeps the prompt cache warm across tier changes.
- [`features/tool-compression.md`](features/tool-compression.md) - compact tool
  results and handles.
- [`features/memory.md`](features/memory.md) - durable memory and recall.
- [`features/skills.md`](features/skills.md) - skill discovery, install, and
  authoring.
- [`features/browser.md`](features/browser.md) - browser automation:
  navigate, click, type, screenshot, and JavaScript execution via Chromium,
  plus opt-in attachment to your own Chrome.
- [`flows.md`](flows.md) - Image Flows: node-graph image workflows, the
  `agentos flows` CLI, the `flow_run` agent tool and its cost gate.
- [`acp-agents.md`](acp-agents.md) - delegate coding work to Claude Code,
  Codex, Gemini CLI, Cursor and other ACP harnesses.
- [`features/compaction-and-cache.md`](features/compaction-and-cache.md) -
  long-session compaction and prompt-cache continuity.

## Surfaces and Operations

- [`channels.md`](channels.md) - supported messaging channels and setup flow.
- [`providers-and-models.md`](providers-and-models.md) - LLM provider catalog,
  model selection, and runtime-backed model inspection.
- [`search.md`](search.md) - web search providers and query workflow.
- [`x-search.md`](x-search.md) - xAI-backed X (Twitter) search: setup,
  credentials, and reading the `degraded` flag.
- [`artifacts-and-media.md`](artifacts-and-media.md) - artifacts, generated
  files, images, PDF, and TTS.
- [`tools-and-sandbox.md`](tools-and-sandbox.md) - built-in tools, approvals,
  sandbox posture, and write policy.
- [`approvals-and-permissions.md`](approvals-and-permissions.md) - permission
  profiles, approval commands, workspace containment, and sandbox posture.
- [`agents.md`](agents.md) - durable named agents and workspace defaults.
- [`architecture.md`](architecture.md) - multi-agent architecture in four
  diagrams: routing, the agent team, subagent lifecycle and session access.
- [`scheduling.md`](scheduling.md) - recurring and one-time scheduled work.
- [`github-work.md`](github-work.md) - answer mentions in a repository's issues
  and pull requests with an agent that can only read, and have changes of the code
  written for you to approve.
- [`http-api.md`](http-api.md) - REST HTTP API and WebSocket surface for
  external apps and automation.
- [`remote-access.md`](remote-access.md) - reach a gateway from another
  machine: SSH tunnel, Tailscale Serve, reverse proxy, token rotation.
- [`container-gateway.md`](container-gateway.md) - run the gateway in a
  container on a server and connect the desktop app as an external gateway.
- [`mcp.md`](mcp.md) - Connect AgentOS to external MCP servers (client): config, `agentos mcp`, tool filters, reconnects.
- [`mcp-server.md`](mcp-server.md) - MCP server bridge for MCP-capable clients.
- [`usage-and-cost.md`](usage-and-cost.md) - token usage, estimated cost, and
  cost investigation workflow.
- [`diagnostics-and-replay.md`](diagnostics-and-replay.md) - diagnostics,
  raw capture guidance, and read-only turn replay.
- [`operations.md`](operations.md) - sessions, cron, usage, diagnostics,
  migration, MCP server, and install inventory commands.
- [`install.md`](install.md) - every install path, installer options, upgrade
  flags, public binding, and Docker.
- [`troubleshooting.md`](troubleshooting.md) - common install/runtime issues.
- [`glossary.md`](glossary.md) - short definitions for product terms.

## Improve These Docs

Documentation improvements are welcome. Start with
[`contributing-docs.md`](contributing-docs.md) for docs-specific guidance, then
open a small pull request against `main`.

Fast paths:

- Report a stale command, broken link, or confusing page with the
  [documentation issue template](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml).
- Edit the affected Markdown page on GitHub and open a focused pull request
  against `main`.
- For new feature documentation, keep independent features on independent pages
  under `docs/features/`.

## Design Principle

AgentOS documentation should help users run the product first, then
understand its special advantages. Mechanism-heavy runtime detail belongs in
developer design notes or source comments, not in the first-run path.

---

[Product guide](../README.product.md) · [Improve these docs](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml) · [Contributing](../CONTRIBUTING.md)
