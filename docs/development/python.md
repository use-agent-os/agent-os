# Python development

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

During iteration run Ruff check and format on the changed Python files only.
Keep the [dependency bounds](../../CONTRIBUTING.md#dependency-bounds) when
adding or updating dependencies. See the [source map](architecture.md) for
module responsibilities and import boundaries.
