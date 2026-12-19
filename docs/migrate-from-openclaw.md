# Migrate from OpenClaw to AgentOS

Move your OpenClaw home (~/.openclaw) to AgentOS: persona, memory and skills are copied, crypto wallets are not, and your OpenClaw home is left in place.

This guide moves an existing OpenClaw home (`~/.openclaw`) into AgentOS, step by
step. It is a short walkthrough; [`../MIGRATION.md`](../MIGRATION.md) is the full
reference, including every conflict rule. Not sure
AgentOS fits? Read [`agentos-vs-openclaw-vs-hermes.md`](agentos-vs-openclaw-vs-hermes.md) first.

## Before you start

- Stop any AgentOS gateway that uses the target home.
- Make a manual backup of `~/.agentos` if you want whole-home rollback. The
  migrator backs up items it overwrites, but it does not create a complete
  snapshot of `~/.agentos`.
- Without `--apply`, nothing is written. A dry run is safe.

## 1. Install AgentOS

```sh
uv tool install --python 3.12 "use-agent-os[recommended]"
```

This needs Python 3.12+ and `uv`. Node.js 22+ is needed only if you install from
source; you do not need OpenClaw's Node version for AgentOS. Other install options
are in [`install.md`](install.md).

## 2. Preview

```sh
agentos migrate openclaw --json
```

Read the report. If your OpenClaw home is not at `~/.openclaw`:

```sh
agentos migrate openclaw --source /path/to/.openclaw --json
```

## 3. Apply

```sh
agentos migrate openclaw --apply
```

This does not copy secrets. Only after you have read the report and agree to copy
recognized provider keys:

```sh
agentos migrate openclaw --apply --migrate-secrets
```

## 4. Resolve conflicts

Imported skills that clash with existing ones are skipped by default. To keep both:

```sh
agentos migrate openclaw --apply --skill-conflict rename
```

If `SOUL.md`, `USER.md` or `AGENTS.md` already have content, choose with
`--persona-conflict prompt|use-agentos|use-openclaw|merge|skip`. Details are in
[`../MIGRATION.md`](../MIGRATION.md).

## 5. Optional: only user data

To migrate only persona, memory and skills, and leave config and runtime artifacts out:

```sh
agentos migrate openclaw --preset user-data --apply
```

The default preset is `full`.

## 6. Both OpenClaw and Hermes Agent

```sh
agentos migrate --source openclaw,hermes --apply
```

OpenClaw runs first, then Hermes. Coming from Hermes only? See
[`migrate-from-hermes.md`](migrate-from-hermes.md).

## What gets migrated

- Workspace persona files such as `SOUL.md`, `AGENTS.md` and `USER.md`.
- Long-term and daily memory where supported.
- User and shared skills, under `~/.agentos/skills/openclaw-imports/`.
- TTS assets; unsupported TTS configuration is archived for review.
- Command allowlists and model config.
- Provider keys, only with `--migrate-secrets`.
- MCP server definitions that AgentOS has native fields for.
- Telegram, Discord and Slack channel config.
- Selected agent and tool settings that have AgentOS-native equivalents.

## What does not get migrated

- WhatsApp and Signal settings are detected, but AgentOS does not create native
  channel entries for them.
- Some advanced MCP fields (headers, auth, cwd, include, exclude) are not mapped.
- Gateway, session, browser, approval, logging, plugin, cron, hook, memory
  backend, skills registry and UI settings are archived for review, not applied.
- OpenClaw allowlists do not become AgentOS admin senders.
- Your crypto wallets and trade history do not come across. AgentOS uses its own
  wallet vault, so set that up separately.

## Check it worked

```sh
agentos gateway start --json
agentos chat
```

Or one prompt:

```sh
agentos agent -m "Briefly summarize your active persona and available memory."
```

Also look at `~/.agentos/workspace/`, `~/.agentos/skills/openclaw-imports/`, and
`~/.agentos/migration/openclaw/<timestamp>/summary.md` and `MIGRATION_NOTES.md`.

## Going back

The migrator copies from `~/.openclaw` into `~/.agentos`; it does not delete your
OpenClaw home, so OpenClaw is still there. There is no automatic rollback and no
`agentos export` command. If the result is wrong, stop the gateway, review the
report, and re-run with a narrower `--preset`, `--include` or `--exclude`.

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
