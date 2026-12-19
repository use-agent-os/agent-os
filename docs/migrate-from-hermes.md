# Migrate from Hermes Agent to AgentOS

Move your Hermes Agent home (~/.hermes) to AgentOS: persona, memory and skills are copied, crypto wallets are not, and your Hermes home is left in place.

This guide moves an existing Hermes Agent home (`~/.hermes`) into AgentOS, step
by step. It is a short walkthrough; [`../MIGRATION.md`](../MIGRATION.md) is the
full reference, including every conflict rule and the OpenClaw path. Not sure
AgentOS fits? Read [`agentos-vs-openclaw-vs-hermes.md`](agentos-vs-openclaw-vs-hermes.md) first.

## Before you start

- Stop any AgentOS gateway that uses the target home.
- Make a manual backup of `~/.agentos` if you want whole-home rollback. The
  migrator backs up items it overwrites, but it does not create a complete
  snapshot of `~/.agentos`.
- Without `--apply`, nothing is written. A dry run is safe: the report is printed
  (or emitted as JSON with `--json`) so you can read it before you decide.
- The Hermes migrator covers a smaller surface than the OpenClaw one. Read the
  dry-run report carefully before applying.

## 1. Install AgentOS

```sh
uv tool install --python 3.12 "use-agent-os[recommended]"
```

This needs Python 3.12+ and `uv`. Other install options, including the macOS app,
are in [`install.md`](install.md).

## 2. Preview

```sh
agentos migrate hermes --json
```

Read the report. If your Hermes home is not at `~/.hermes`:

```sh
agentos migrate hermes --source /path/to/.hermes --json
```

If you use a Hermes profile (a folder under `~/.hermes/profiles`):

```sh
agentos migrate hermes --profile work --json
```

## 3. Apply

```sh
agentos migrate hermes --apply
```

This does not copy secrets. Only after you have read the report and agree to copy
recognized provider keys and channel tokens:

```sh
agentos migrate hermes --apply --migrate-secrets
```

## 4. Resolve conflicts

Imported skills that clash with existing ones are skipped by default. To keep both:

```sh
agentos migrate hermes --apply --skill-conflict rename
```

`--skill-conflict overwrite` replaces the existing skill after saving a backup
next to it. To replace existing workspace files (`SOUL.md`, `MEMORY.md`,
`USER.md`), add `--overwrite`; the prior content is saved as
`<name>.backup.<timestamp>` first. Details are in [`../MIGRATION.md`](../MIGRATION.md).

## 5. Optional: only user data

To migrate only persona, memory and skills, and leave config and runtime artifacts out:

```sh
agentos migrate hermes --preset user-data --apply
```

The default preset is `full`. `--include` adds option ids on top of the preset,
so to leave things out of a `full` run, use `--exclude`, for example:

```sh
agentos migrate hermes --exclude telegram-settings,discord-settings,slack-settings --apply
```

## 6. Both Hermes Agent and OpenClaw

```sh
agentos migrate --source openclaw,hermes --apply
```

OpenClaw runs first, then Hermes. Coming from OpenClaw only? See
[`migrate-from-openclaw.md`](migrate-from-openclaw.md).

## What gets migrated

- Persona and user files such as `SOUL.md`, `MEMORY.md` and `USER.md`.
  Hermes branding in this prose is usually rewritten to AgentOS (not when the
  text describes both as separate things), and the original is kept in the
  migration archive for review.
- Hermes skills, under `~/.agentos/skills/hermes-imports/`.
- Model and provider config where AgentOS has a native equivalent, including
  custom providers with a `base_url` (mapped to OpenAI-compatible providers).
- Search config and MCP server definitions where supported.
- Recognized provider keys, only with `--migrate-secrets`. Environment values that
  are not secrets are migrated without it.
- Telegram, Discord and Slack channel tokens, only with `--migrate-secrets`.
- Selected plugin and cron artifacts and unsupported runtime artifacts are
  archived for review.

## What does not get migrated

- Live runtime state: active sessions, process state and gateway state.
- Some option ids are accepted but not implemented yet: `workspace-files`,
  `tools-config`, `browser-config`, `session-config`, `gateway-config`,
  `approvals-config`, `logging-config` and `memory-backend`. They show up in the
  report as `status: deferred`, so the gap is visible. Review browser, tool,
  session, gateway, approval and logging settings by hand.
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

Also look at `~/.agentos/workspace/`, `~/.agentos/skills/hermes-imports/`, and
`~/.agentos/migration/hermes/<timestamp>/summary.md` (written when you apply).

## Going back

The migrator copies from `~/.hermes` into `~/.agentos`; it does not delete your
Hermes home, so Hermes is still there. There is no automatic rollback. If the
result is wrong, stop the gateway, review the report, and re-run with a narrower
`--preset`, `--include` or `--exclude`.

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
