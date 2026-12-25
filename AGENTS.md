# AgentOS — Agent Instructions

Token-efficient Python agent runtime with native agentic trading,
MCP-native tools, on-device Pilot Router, durable memory, a layered sandbox,
and multi-channel messaging (Web UI, CLI, chat). One shared turn loop drives every client.

- **Language / runtime:** Python **3.12+** only.
- **Package manager:** **uv** (not pip/poetry). Never edit lockfiles by hand.
- **License:** Apache-2.0 (see `LICENSE` + `NOTICE`; core derived from
  OpenSquilla — attribution in `THIRD_PARTY_NOTICES.md`). Default LLM
  provider: **OpenRouter** (Bankr selectable).
- **PRs target `main`.** Keep them small, focused, and test-covered.

## Start here

1. Identify the acceptance criteria and check `git status --short --branch`.
   Preserve user changes. Follow [CONTRIBUTING.md](CONTRIBUTING.md) for
   issue search, labels, assignment and the three-day inactivity policy.
   Check the assignee before starting. Do not duplicate another contributor's work.
2. Apply the [CodeGraph rule](#codegraph) before locating code. Read all matching
   guides in the table, even if your client only loads the root instructions.
   Paths in examples are relative to the repository root unless specified.
3. Trace callers and tests. Find existing implementations before introducing
   abstractions. Identify contract and documentation changes and plan the
   smallest coherent patch. State assumptions that affect behavior.

## Task routing

Read every applicable row. Scoped guides extend these rules. When changing
multiple subsystems, verify each one and the boundaries between them.

| Scope | Guide and required focus |
|---|---|
| Setup, CI, commits and PRs | [Quality gates](docs/development/quality-gates.md) for setup, check order, desktop triggers and shard reproduction |
| Python, scripts and dependencies | [Python](docs/development/python.md) and [source map](docs/development/architecture.md) for typing, metrics and import boundaries |
| Tests and behavior changes | [Test policy](tests/AGENTS.md) for fixtures, markers and baseline checks |
| Engine, trading or sandbox | [Runtime](docs/development/runtime.md) for turn lifecycle, approvals and isolation |
| Gateway RPC and events | [Contracts](docs/development/gateway.md) for specs, registry, schema generation and verification |
| CLI, config, ports or paths | [CLI](docs/development/cli.md) for lazy registration and updates to both operator guides |
| Bundled skills | [Skills](docs/development/skills.md) for UTF-8 and subprocess handling |
| Web and shared frontend | [Frontend](frontend/AGENTS.md) for boundaries and web documentation |
| Desktop or shared frontend outside `frontend/src/web/` | [Desktop](desktop/AGENTS.md) for IPC, renderer limits and bundle checks |
| Product docs | [Docs guide](docs/contributing-docs.md) for links and examples |
| Version bump or release | [Release](docs/development/release.md) and [SOP](RELEASES.md#release-sop) |
| PR review | [Review checklist](docs/development/code-review.md). Require a linked issue before reviewing. |

The bootstrap and role templates under `src/agentos/` are runtime content.
Keep contributor guides outside the installed Python package.

## Safety

- Never weaken sandbox layers, validation, approval gates or tests to make a
  change pass. Report suspected vulnerabilities via [SECURITY.md](SECURITY.md),
  never in public issues or PRs.
- The installed desktop gateway uses its own CLI and shares live state with
  the checkout. Editing source does not update that installation.
  Never claim a gateway approval surface from a probe or bypass
  `ApprovalQueueOwnedByGatewayError`.
- Before importing AgentOS outside pytest, use a scratch environment.
  In a temporary POSIX shell, stop if creating the directory fails.

```sh
scratch=$(mktemp -d) || exit 1
export AGENTOS_STATE_DIR="$scratch/state"
export AGENTOS_LOG_DIR="$scratch/logs"
export AGENTOS_VAULT_KEK_DIR="$scratch/vault-keys"
```

- Pytest supplies isolated defaults in `tests/conftest.py`. Ensure existing
  environment overrides do not point at live directories.
- Never commit secrets, real transcripts, private fixtures, channel IDs,
  local paths or scratch files. Preserve committed ONNX weights.
- Declare third-party origins and licenses in the PR and update
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Follow the
  [license policy](CONTRIBUTING.md#third-party-origins).

## Implementation and completion

- Match surrounding conventions. Reuse existing utilities and types. Avoid
  speculative dependencies, unrelated refactors and broad formatting.
  Preserve public APIs and wire formats unless the task calls for changes.
  Handle errors explicitly. Regenerate derived files with their tools.
- Add or update public regression tests for every bug fix and behavior
  change. Keep default tests offline, deterministic, credential-free and
  fork-safe. Live and costly tests require explicit opt-in.
- Run focused tests first, then applicable lint, type and integration checks.
  Before every commit or PR run the [full gate](docs/development/quality-gates.md#full-gate)
  in order. All checks must pass, including applicable desktop checks.
- Review the final diff and verify each acceptance criterion. Update related
  contracts, generated files and docs together. Report what changed, commands
  and results, skipped checks, unresolved failures and remaining risks.
  Never claim an unrun check passed.

## Commits & PRs

- **Conventional Commits** with a scope, matching the git history:
  `feat(provider)!: …`, `fix(gateway): …`, `docs(...)`, `chore(...)`,
  `refactor(...)`. Use `!` for breaking changes.
- Commit or push **only when asked**. If on `main`, branch first.
- PRs go against `main` and **must** link their issue: `Fixes #123` /
  `Closes #123` when the PR fully resolves it, `Refs #123` when it does not.
  Open an issue first if none exists. Preserve co-authorship with
  `Co-authored-by:` trailers on squash/rebase.
- After merging a PR that partially resolves an issue (`Refs`), leave the
  issue open and [update its progress](docs/development/code-review.md#after-merge).
  Link the merged PR and list what it completed and what remains.
- Follow the [PR template](.github/pull_request_template.md). Never tag,
  push a tag or publish a release without explicit authorization.

<!-- CODEGRAPH_START -->
## CodeGraph

In repositories indexed by CodeGraph (a `.codegraph/` directory exists at the repo root), reach for it BEFORE grep/find or reading files when you need to understand or locate code:

- **MCP tools** (when available): `codegraph_explore` answers most code questions in one call — the relevant symbols' verbatim source plus the call paths between them. `codegraph_node` returns one symbol's source + callers, or reads a whole file with line numbers. If the tools are listed but deferred, load them by name via tool search.
- **Shell** (always works): `codegraph explore "<symbol names or question>"` and `codegraph node <symbol-or-file>` print the same output.

If there is no `.codegraph/` directory, skip CodeGraph entirely — indexing is the user's decision.
<!-- CODEGRAPH_END -->
