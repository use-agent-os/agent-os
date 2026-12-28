# Glossary

This glossary defines common AgentOS terms in user-facing language. It is
not a runtime design document.

## Agent

A named AgentOS identity with defaults such as model, workspace, name, and
description. The built-in `main` agent is always available.

Read: [`agents.md`](agents.md)

## Artifact

A file or media output produced by a run, such as an HTML page, report, image,
spreadsheet, PDF, or slide deck.

Read: [`artifacts-and-media.md`](artifacts-and-media.md)

## Approval

A human decision required before a sensitive tool action can continue. Approval
behavior depends on the surface, permission profile, and tool policy.

Read: [`approvals-and-permissions.md`](approvals-and-permissions.md)

## Channel

A messaging integration such as Telegram, Slack, Discord, terminal, or
websocket-style clients.

Read: [`channels.md`](channels.md)

## Compaction

The process of reducing old context in a long session so the agent can continue
within the model's context budget.

Read: [`features/compaction-and-cache.md`](features/compaction-and-cache.md)

## Diagnostics

Runtime logging controls used to understand routing, provider behavior,
compaction, tool compression, cache behavior, and delivery failures.

Read: [`diagnostics-and-replay.md`](diagnostics-and-replay.md)

## Gateway

The local server behind the Web UI, channels, sessions, approvals, diagnostics,
usage, and RPC clients.

Read: [`gateway.md`](gateway.md)

## Memory

Durable user or project context that can be searched and recalled later without
stuffing every old transcript into the active prompt.

Read: [`features/memory.md`](features/memory.md)

## Permission Mode

How much the agent may do without asking you: `ask` (every file change and command asks first),
`auto` (ordinary work runs, risky work asks; the default) or `bypass` (nothing
asks except moving money). Set with `permissions.mode`, `--permissions` or
`/permissions`. Formerly "permission profile" (`restricted`, `on`, `bypass`,
`full`).

Read: [`approvals-and-permissions.md`](approvals-and-permissions.md)

## Provider

An LLM backend configured for AgentOS, such as OpenRouter, OpenAI,
Anthropic, Gemini, DeepSeek, DashScope, or Ollama.

Read: [`providers-and-models.md`](providers-and-models.md)

## Replay

A read-only view of a recorded turn from the decision log. Replay does not
re-run tools.

Read: [`diagnostics-and-replay.md`](diagnostics-and-replay.md)

## Scheduler

The `agentos cron` feature for recurring and one-time AgentOS runs.

Read: [`scheduling.md`](scheduling.md)

## Session

A durable conversation or task history. Sessions can be listed, resumed,
exported, aborted, or deleted.

Read: [`sessions.md`](sessions.md)

## Skill

A reusable package of task-specific guidance, scripts, or workflow instructions
that AgentOS can load when needed.

Read: [`features/skills.md`](features/skills.md)

## Pilot Router

AgentOS's local routing layer for choosing an appropriate model tier per
turn. Every routing strategy — the default `pilot-v1` local ML model and the
LLM judge — runs inside it.

Read: [`features/agentos-router.md`](features/agentos-router.md)

## pilot-v1

The default Pilot Router strategy: an AgentOS-native, English-optimized local
ML model (MiniLM embeddings + ONNX) that picks the tier on-device with no LLM
call.

Read: [`features/agentos-router.md`](features/agentos-router.md#the-pilot-strategy)

## Ticket

One request made to an agent on GitHub, and every follow-up in the same
thread. Each of its runs has a session of its own. It stays open until you stop
it or give the work to another agent.

Read: [`github-work.md`](github-work.md)

## Tool Compression

A context-saving feature that keeps large tool results useful while sending a
smaller preview to the model.

Read: [`features/tool-compression.md`](features/tool-compression.md)

## Workspace

The local directory a task is allowed or expected to work in. Workspace flags
help contain file and shell work.

Read: [`tools-and-sandbox.md`](tools-and-sandbox.md)

---

[Docs index](README.md) · [Product guide](../README.product.md) · [Improve this page](contributing-docs.md) · [Report a docs issue](https://github.com/use-agent-os/agent-os/issues/new?template=docs_report.yml)
