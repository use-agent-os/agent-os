# Test development

Use the [full gate](../docs/development/quality-gates.md) before commits and PRs.
For iteration run a subsystem or a single node, e.g. `uv run pytest tests/test_engine -q`.
See [test isolation](conftest.py) and the [root safety rules](../AGENTS.md#safety).

## Test policy

- Default tests **must be offline, deterministic, credential-free, and fork-safe.**
  Do **not** add network, provider, browser, or channel dependencies to the
  default `pytest` path.
- Live/costly tests are opt-in via markers and excluded from the default run:
  `llm`, `llm_smoke`, `llm_costly`, `llm_tools`, `llm_gateway`, `llm_image`,
  `webui_browser`, `live_channel`, etc. Run a marker group explicitly, e.g.
  `uv run pytest -m llm_smoke`. The filter `-m "not llm"` only excludes tests marked `llm`.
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

Reproduce suspected baseline failures on a clean checkout of the base revision
with the same command and environment. Report unresolved failures explicitly.
