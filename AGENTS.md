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

## Setup

```sh
uv sync --extra dev --extra recommended                        # dev deps + local embeddings
uv sync --extra dev --extra recommended --frozen               # match CI exactly
npm --prefix frontend ci                                       # Node 22+; React console deps
```

## Quality gate — run before every commit / PR

Run these in order; all must pass. CI (`.github/workflows/ci.yml`) runs the
same checks, but splits the test suite across runners (see below):

```sh
python scripts/build_control_ui.py build        # clean, build, license, verify React dist
npm --prefix frontend run check                 # tsc, eslint, prettier, vitest
uv run ruff check src tests                    # lint (E, F, I, N, W, UP; line-length 100)
uv run mypy src/agentos --show-error-codes     # type check
uv run pytest -q -n auto -m "not slow"         # full test suite, parallel (pytest-xdist)
uv run pytest -q -m slow                       # slow/benchmark tests, serially
uv build --wheel                               # packaging must not break
```

On a high-core machine `-n auto` starts one worker per core and can exhaust
RAM; cap it with `-n <k>` (e.g. `-n 6`).

### CI layout

- `ubuntu-quality` (ruff, mypy, metric-name and leak smoke checks, wheel
  build), `frontend-check` (`npm --prefix frontend run check`), `desktop`
  (`npm --prefix desktop run check`, see the desktop lane below),
  `release-packaging`, and `workflow-lint` run as separate jobs.
- Tests run as timing-balanced shards: 3 on Ubuntu (`--shard 1/3` … `3/3`)
  and 4 on Windows (`1/4` … `4/4`, pull requests only), each with
  `-n auto -m "not slow"`, plus one serial `-m slow` runner per OS.
  Docs-only changes skip the test jobs.
- **`CI result` is the single required gate.** It fails if any job failed, and
  runs `scripts/ci_test_timings.py check` on the shards' reports to prove they
  partition the suite exactly: every test ran, in exactly one shard.

`--shard=I/N` (`tests/ci_shard.py`) runs only the test files assigned to
shard `I` of `N`, longest first onto the least-loaded shard, using the
per-file seconds in `.github/ci-test-timings.json`. The split depends only on
the collected files and that table, so a shard reproduces locally:

```sh
uv run pytest tests -q -n 6 -m "not slow" --shard=2/3 --shard-report=/tmp/shard-2.json
```

The table is keyed by `platform.system()` and has one table per CI OS (Linux
and Windows): the same file costs more on Windows, and not by the same factor
for every file. `--shard-timings-os=Windows` splits by the Windows table on
any machine, so `--shard=I/4 --shard-timings-os=Windows` picks the same files
as Windows shard `I`.

**Shard timings.** Adding, removing or renaming a test file needs no timing
update: a file missing from the table costs the average, and stale entries
only hurt balance, never coverage. When shards drift out of balance, download
the `shard-report-*` artifacts of several recent green runs (pull request runs
and the daily run on `main` carry both OSes, a push to `main` only Linux) and
refit. Each shard runs on a runner of its own whose speed varies from run to
run, so a file's timing is its median over all the reports given; per-OS
tables the reports do not cover are kept:

```sh
gh run download <run-id> -p 'shard-report-*' -D reports/<run-id>    # once per run
python scripts/ci_test_timings.py fit reports/*/*/shard-report.json  # rewrites .github/ci-test-timings.json
python scripts/ci_test_timings.py check --require Linux <one run's shard-report.json>...  # what CI result runs
```

Fast inner loop while iterating:

```sh
uv run pytest tests/test_engine -q                 # one subsystem
uv run pytest tests/path/test_x.py::test_name -q   # one test
uv run ruff check src/agentos/<changed>            # lint just what you touched
uv run ruff format src tests                       # autofix formatting
```

### Test policy

- Default tests **must be offline, deterministic, credential-free, and fork-safe.**
  Do **not** add network, provider, browser, or channel dependencies to the
  default `pytest` path.
- Live/costly tests are opt-in via markers and excluded from the default run:
  `llm`, `llm_smoke`, `llm_costly`, `llm_tools`, `llm_gateway`, `llm_image`,
  `webui_browser`, `live_channel`, etc. Run a marker group explicitly, e.g.
  `uv run pytest -m llm_smoke`. Skip them all with `-m "not llm"`.
- **Keep tests fast and clock-independent:**
  - No real sleeps or waits on wall-clock timers. Inject or fake the clock,
    and clamp a poll wait to the remaining deadline in `src` rather than
    sleeping a full interval past it.
  - No real network dials — not even to an unroutable address, which hangs
    until the connect timeout. Stub the probe.
  - Vault/crypto tests use the fast test KDF (`FAST_KDF` in
    `tests/test_trading/conftest.py`), never the production KDF cost.
  - Mark genuinely slow or serial-only tests `@pytest.mark.slow`; they run
    on their own runner, outside the shards.
  - Check a new test's cost with `--durations=25` (CI prints it per shard).
- Add or update a **public regression test** for every behavior change or bugfix.
- Private/maintainer-only fixtures live under `tests/_private/` (excluded from
  collection and from the public tree). Never commit real transcripts,
  credentials, channel IDs, or local paths.

> A small set of pre-existing failures (some `onboard_cmd` ANSI-width tests and
> Docker-migration tests) fail independently of your change — verify against a
> clean tree before attributing a failure to your work.

## Frontend lane (React console)

The React console lives in `frontend/` (Node >= 22) and builds to
`src/agentos/gateway/static/dist/` (gitignored; built at release).

Layout:

- `frontend/src/web/` is the web console: `main.tsx` boots `web/app`; pages,
  settings and chat live under `web/features`, the rail and connection under
  `web/shell`. An eslint boundary rule (`WEB_BOUNDARY` in
  `frontend/eslint.config.js`) keeps it from importing legacy DOM renderers
  and page components.
- `frontend/src/{lib,services,stores,components,i18n}` and
  `frontend/src/views/**` are shared with the desktop app, which imports them
  through its `@/` alias: `views/**` keeps the `logic.ts` helpers and the
  legacy chat components only the desktop still renders. Changing any of them
  means also running `npm --prefix desktop run check`; CI's `desktop` job runs
  it on every pull request that changes them. New web UI goes under `web/`,
  not `views/`.
- `node frontend/scripts/ui-closure.mjs` lists files neither the web console
  nor the desktop reaches; delete those with their tests rather than keep them.
- `docs/web-ui.md` is pinned by `*-doc.test.ts` files under `frontend/src/web`
  (routes, pages, settings sections, shortcuts, connection states): update the
  doc in the same change. An opt-in real-browser UI audit is described there.

- Touched `frontend/**`? Run `cd frontend && npm run check` (tsc, eslint,
  prettier, vitest) before committing. CI enforces this.
- Python-only inner loops do not require Node. The final wheel/release gate does:
  run `python scripts/build_control_ui.py build` so the artifact contains a
  fresh verified UI and exact third-party license ledger.
- The production gateway serves only the generated React bundle. A missing or
  invalid bundle returns an actionable `503`; it never falls back to the
  retired console.
- Dev loop: `agentos gateway run` + `cd frontend && npm run dev`
  (Vite proxies `/ws` and `/control/api` to the gateway).

## Developing while the app is running

The desktop app's gateway is a separate install (`~/.local/bin/agentos`, its
own uv tool venv); editing `src/` does not reach it until you upgrade it. What
the two *do* share is `~/.agentos` — sessions, wallets, and the approval queue
the app's "Approval needed" dialog reads.

- `pytest` is already isolated: `tests/conftest.py` points `AGENTOS_STATE_DIR`
  at a per-run temp directory.
- Anything else you run from the checkout that imports `agentos` — a probe
  script, `uv run python -c …`, a notebook — must set `AGENTOS_STATE_DIR` to
  a scratch directory first, or it reads and writes the live app's state.
- The approval queue refuses a write from a process that shares a state
  directory with a live gateway but has no approval surface of its own
  (`ApprovalQueueOwnedByGatewayError`). The CLI claims a surface at startup;
  library callers do not. A probe that queued `bash -c "rm -rf /etc"` into
  the running app's dialog is what this guards against — do not work around
  it by claiming the surface from a script.

## Desktop lane (Electron shell)

The macOS desktop app lives in `desktop/` (Electron + React + TypeScript,
Node >= 22). **macOS only** for now: no Windows/Linux branches, and none
should be added without a decision. It supervises the installed `agentos`
CLI and talks to the same gateway over loopback. See `desktop/README.md`
for the layout and the theme system.

**It shares logic with `frontend/`, never UI.** The renderer imports the
console's transport, chat hooks and transcript renderer through the `@/`
alias (which points at `frontend/src`), and keeps its own components under
`~/`. Do not import a `frontend/` stylesheet or a presentational component
into `desktop/`: the desktop skins the shared transcript class names itself,
and must not end up looking like the web console.

- Touched `desktop/**`? Run `cd desktop && npm run check` (tsc for node + web
  targets, eslint, prettier, vitest) before committing. Touching
  `frontend/src` from a desktop change means running the frontend gate too.
- CI's `desktop` job runs that check on Ubuntu, and must pass, when a PR
  touches `desktop/**`; anything under `frontend/**` except
  `frontend/src/web/**` (so `frontend/package*.json` and the console's configs
  count); `.github/workflows/ci.yml` or `.github/scripts/classify-ci-changes.sh`
  (where the gate is defined); or `.ci/run-all`. A change to
  `desktop-release.yml` alone does not run it (the check runs none of that
  workflow's steps; actionlint and `tests/test_ci` cover it). It installs with
  `npm ci --force --ignore-scripts` because the manifest declares
  `os: darwin`. It is a check only: the app still ships from the macOS release
  workflow.
- Not part of the Python wheel or `build_control_ui.py`; packaging is
  `cd desktop && npm run package:mac`.
- The renderer must never import `electron` or Node APIs; everything crosses
  the typed `window.agentos` bridge defined in `desktop/src/shared/ipc.ts`.

## Source layout — `src/agentos/`

Every client hits one local **gateway**; the gateway runs turns through the
shared **engine** loop, which calls the **router** to pick a model and executes
**tools** inside the **sandbox**.

| Package | Responsibility |
|---|---|
| `engine/` | Agent core state machine / turn loop (lazy public surface — import `agentos.engine.types` without dragging in the world). |
| `gateway/` | ASGI gateway: WebSocket, middleware, RPC, sessions, approvals, task runtime. |
| `agentos_router/` | Local model router — picks the cheapest capable model per turn. Default strategy `pilot-v1` (on-device ML, MiniLM+ONNX, no LLM call); alternative `llm_judge` strategy tiers each turn via a small LLM call. |
| `provider/` | Unified LLM provider abstraction (OpenRouter, Bankr, OpenAI, Anthropic, Ollama, DeepSeek, Gemini, Qwen, …). |
| `tools/` | Tool Registry + built-in tools (`ToolContext`, `RegisteredTool`, `ToolError`). |
| `sandbox/` | Layered sandbox & security grading. Safe to import at startup (no subprocess/FS probing). |
| `memory/` | Durable persistent memory + on-device embeddings. `memory/models/` holds committed ONNX weights — **do not delete**. |
| `skills/` | Six-layer skill system; bundled skills in `skills/bundled/`, experimental in `skills/exp/`. |
| `channels/` | Channel adapters: Terminal, WebSocket, Slack, Discord, Telegram, and others. |
| `cli/` | Typer CLI. Entry points: `agentos` → `cli.main:app`, `gateway` → `cli.main:gateway_app`. A new root command gets a row in `ROOT_COMMANDS` (`cli/lazy_group.py`), not `app.add_typer` in `main.py`; `tests/test_cli/test_cli_lazy_root.py` fails if a command is missing from the table or its summary differs from the command's own help. |
| `mcp/`, `mcp_server/` | MCP client + AgentOS-as-MCP-server. |
| `onboarding/` | First-run setup / provider selection. |
| `scheduler/` | Cron / scheduled agent work. |
| `search/` | Built-in web search + content extraction. |
| `session/`, `persistence/` | Session state and SQLite/SQLModel storage (migrations under top-level `migrations/`). |
| `session_messaging/` | One session reaching another: who may (`policy`), how a message joins a busy session (`queue_modes`), sending (`service`), the record a message travels with (`envelope`), the answer a request owes its sender (`replies`), and the durable outbox of results owed to another session (`outbox`). A leaf: imports nothing else from `agentos` (the tools' adapter is `tools/session_access.py`). |
| `safety/`, `identity/`, `health/`, `observability/` | Guardrails, identity, health checks, structured logging/metrics. |

Docs live in `docs/` (`docs/README.md` is the index); helper scripts in `scripts/`.

## Conventions

- **Style is enforced by ruff** — target `py312`, line length **100**, rule sets
  `E,F,I,N,W,UP`. Run `ruff format` rather than hand-aligning. Match the
  surrounding file's idiom, naming, and comment density; don't restyle
  untouched code.
- **Typing:** new/changed code should pass `mypy` (`warn_return_any`,
  `warn_unused_configs`). Don't silence errors with a blanket `# type: ignore` —
  narrow the type, or add a scoped override in `pyproject.toml` only when a
  module is genuinely unstubbed.
- **Config / env:** runtime settings come from `AGENTOS_*` env vars
  (pydantic-settings). Grep existing usages before inventing a new one; keep the
  nested `AGENTOS_SECTION__FIELD` convention.
- **Metric names are contract.** CI asserts specific counters
  (`agentos_queue_depth`, `in_flight_turns_total`, `turn_cancellations_total`,
  `queue_full_errors_total`) stay in `gateway/task_runtime.py` — don't rename them.
- **Third-party origin:** vendored/adapted/ported code must be declared in the PR
  with upstream URL + license, and update `THIRD_PARTY_NOTICES.md`. Permissive
  (MIT/BSD/ISC/Apache-2.0) is fine; (A/L)GPL/SSPL/unclear needs maintainer sign-off.
- **CLI changes update the self-operation skill.** Any change to the CLI surface
  or its contracts — commands/subcommands, flags, config keys or precedence,
  default port, state paths — must be checked against
  `src/agentos/skills/bundled/agentos/SKILL.md` (and `docs/cli.md`) and those
  docs updated in the same PR so the bundled operator guide never drifts from
  the real CLI.
- **Bundled skill scripts write UTF-8.** A script under
  `src/agentos/skills/bundled/*/scripts/` runs on the interpreter AgentOS runs
  on and its output is read back as UTF-8, but its console may be cp1252 or
  cp936. Import from `agentos.skills.stdio`: call `configure_utf8_stdio()` at
  the top of `main` (`stdin=True` if the script reads a piped payload), or use
  `write_stdout()` for a single result payload; pass `**SUBPROCESS_UTF8` to a
  `subprocess.run` that decodes a child's output. `tests/test_skill_stdout_utf8.py`
  fails a new script that does neither.
- **RPC methods have a wire contract.** Each handler module `gateway/rpc_<x>.py`
  has `gateway/contract/methods/<x>.py` with `SPECS` (params and result
  models) and `PENDING`. Tests run with `AGENTOS_RPC_CONTRACT=strict`, so a
  specced method whose handler returns (or accepts) a shape its spec does not
  describe fails any test that calls it: change the spec with the handler. A
  method added to `frontend/src/lib/required-methods.ts` or the desktop list
  needs a `PENDING` entry or a spec. After changing a spec, run
  `uv run python scripts/protocol_schema.py write` and commit the JSON and the
  TypeScript types it writes to `frontend/src/lib/protocol/`. A params field
  the handler reads under two spellings (`taskId` / `task_id`) is listed as
  two optional fields; a result lists one spelling, so give a model used as
  both params and result no aliases, or use one model for each.
- **Gateway events have a registry.** Every event name the gateway sends is
  in `gateway/contract/events.py`: a fixed name in `FIXED_EVENTS`, or a
  member of a family (`session.event.<AgentEvent kind>`,
  `task.<AgentTaskStatus>`, `session.event.task_group.<TaskGroupPhase>`). A
  new name goes there in the same change; `tests/test_gateway/test_event_registry.py`
  and strict mode in the suite fail on one that is missing. Then run
  `uv run python scripts/protocol_schema.py write` and commit `_events.json`.

## Commits & PRs

- **Conventional Commits** with a scope, matching the git history:
  `feat(provider)!: …`, `fix(gateway): …`, `docs(...)`, `chore(...)`,
  `refactor(...)`. Use `!` for breaking changes.
- Commit or push **only when asked**. If on `main`, branch first.
- PRs go against `main` and **must** link their issue: `Fixes #123` /
  `Closes #123` when the PR fully resolves it, `Refs #123` when it does not.
  Open an issue first if none exists. Preserve co-authorship with
  `Co-authored-by:` trailers on squash/rebase.
- Issue labeling, claiming, assignment, and the 3-day unassignment policy live
  in [`CONTRIBUTING.md`](CONTRIBUTING.md) — follow it before starting work.
- This repo is **public** — never commit secrets, tokens, real provider
  transcripts, local paths, or scratch/editor artifacts. `.gitignore` is
  hardened and `tests/test_public_release_hygiene.py` guards it.

## Version bump (release cut)

Versions are **CalVer, non-padded** (`2026.7.23`, not `2026.07.23`); same-day
re-cuts use a PEP 440 post segment (`2026.7.22.post1`). The tag is `v<version>`
and must match `pyproject.toml` exactly or the release smoke check fails.

Do the bump on a `chore/bump-<version>` branch, one commit
`chore(release): bump version to <version>`, PR to `main`. Every touchpoint
below changes in that same commit — `tests/test_release_consistency.py` and
`tests/test_install_scripts.py` fail the build if any is missed:

| File | What changes |
|---|---|
| `pyproject.toml` | `[project] version` |
| `uv.lock` | `use-agent-os` package version — regenerate with `uv lock`, never hand-edit |
| `CHANGELOG.md` | move `[Unreleased]` entries into a `[<version>]` section; reopen an empty `[Unreleased]` |
| `RELEASES.md` | new row at the top of the table (version, `v<version>`, date, notes) |
| `README.md` | "AgentOS `<version>` is the current release", the pinned `uv tool install` example, and the wheel URL/filename |
| `install.sh` / `install.ps1` | `default_version` / `$defaultVersion` plus the version shown in usage and error text |
| `tests/test_release_consistency.py` | `CURRENT_VERSION` |
| `tests/test_install_scripts.py` | `CURRENT_RELEASE_TAG` |

Then run the full quality gate above (at minimum
`uv run pytest tests/test_release_consistency.py tests/test_install_scripts.py -q`
plus `uv build --wheel`).

Tagging and publishing are a separate, human-gated step — do not tag or push a
tag unless asked. The full SOP (tag, `wheelhouse-release.yml`, draft GitHub
Release review, asset/URL checks) lives in **`RELEASES.md`**; PyPI publishing
waits on a protected-environment approval.

## Code review

Read the linked issue and diff before reviewing.

- Require a linked issue (`Fixes #`, `Closes #`, or `Refs #`). If missing, request one before proceeding.
- Verify the diff fully solves the issue and stays within its scope; flag incomplete fixes, unrelated changes, and unrequested features.
- Check repo conventions and quality requirements, including registries, CLI docs, and third-party notices where relevant.
- Check for leaked secrets or weakened input handling, sandbox, safety, or approval gates. Report suspected vulnerabilities through `SECURITY.md`, not in the public PR.
- Look for dead code, duplicated logic, and overlapping PRs; search the codebase before accepting new code.
- Require public, offline regression tests for behavior changes and bug fixes.

## Security

- Assist with defensive security, authorized testing, and the sandbox/safety
  subsystems. Don't weaken sandbox layers or approval gates to make something
  "just work."
- Report suspected vulnerabilities via `SECURITY.md`, never in public issues/PRs.

<!-- CODEGRAPH_START -->
## CodeGraph

In repositories indexed by CodeGraph (a `.codegraph/` directory exists at the repo root), reach for it BEFORE grep/find or reading files when you need to understand or locate code:

- **MCP tools** (when available): `codegraph_explore` answers most code questions in one call — the relevant symbols' verbatim source plus the call paths between them. `codegraph_node` returns one symbol's source + callers, or reads a whole file with line numbers. If the tools are listed but deferred, load them by name via tool search.
- **Shell** (always works): `codegraph explore "<symbol names or question>"` and `codegraph node <symbol-or-file>` print the same output.

If there is no `.codegraph/` directory, skip CodeGraph entirely — indexing is the user's decision.
<!-- CODEGRAPH_END -->
