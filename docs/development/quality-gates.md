# Development checks

Run commands from the repository root with Python 3.12+, uv and Node 22+.
Use the same frozen dependency set as CI. For intentional dependency changes
follow [Dependency Bounds](../../CONTRIBUTING.md#dependency-bounds).

## Setup

```sh
uv sync --extra dev --extra recommended --frozen
npm --prefix frontend ci
```

For desktop checks install both frontend and desktop dependencies. Use
`npm --prefix desktop ci` on macOS. Ubuntu CI uses
`npm --prefix desktop ci --force --ignore-scripts` for the macOS manifest.

## Full gate

Before every commit and PR run these commands in order. All must pass.
Use a fresh output directory or pass just the newly built wheel to verification.

```sh
python scripts/build_control_ui.py build        # clean, build, license, verify React dist
npm --prefix frontend run check                 # tsc, eslint, prettier, vitest
uv run ruff check src tests scripts/ci_test_timings.py
uv run mypy src/agentos --show-error-codes     # type check
uv run pytest -q -n auto -m "not slow"         # full test suite, parallel (pytest-xdist)
uv run pytest -q -m slow                       # slow/benchmark tests, serially
uv build --wheel
python scripts/build_control_ui.py verify-archive dist/*.whl
```

On a high-core machine `-n auto` starts one worker per core and can exhaust
RAM; cap it with `-n <k>` (e.g. `-n 6`).

Also run both commands below for changes to `desktop/**`, shared frontend
files (anything in `frontend/**` outside `frontend/src/web/**`),
`.github/workflows/ci.yml`, `.github/scripts/classify-ci-changes.sh`
or `.ci/run-all`. CI skips the exact contributor guides listed in the
[classifier](../../.github/scripts/classify-ci-changes.sh).

```sh
npm --prefix desktop run check
npm --prefix desktop run check:bundle
```

The second command builds the app and checks dependencies, preload imports
and renderer bundle budgets. See [CI](../../.github/workflows/ci.yml) for
platform-specific checks. Local checks still apply when CI skips a job.

## CI layout

- `ubuntu-quality` (ruff, mypy, metric-name and leak smoke checks, wheel
  build), `frontend-check` (`npm --prefix frontend run check`), `desktop`
  (both desktop checks above),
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
refit. Set `RUN_ID` to each GitHub Actions run ID before downloading. Each shard runs on a runner of its own whose speed varies from run to
run, so a file's timing is its median over all the reports given; per-OS
tables the reports do not cover are kept:

```sh
gh run download "$RUN_ID" -p 'shard-report-*' -D "reports/$RUN_ID"  # once per run
python scripts/ci_test_timings.py fit reports/*/*/shard-report.json  # rewrites .github/ci-test-timings.json
python scripts/ci_test_timings.py check --require Linux "reports/$RUN_ID"/*/shard-report.json
```
