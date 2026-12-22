# Runtime changes

Follow the [safety rules](../../AGENTS.md#safety) before probing a checkout.
Use the [test policy](../../tests/AGENTS.md) for all three areas.

## Engine

Trace the shared turn loop through the affected gateway and client paths.
Preserve the lazy public imports in `agentos.engine`. For lifecycle changes
cover relevant success, cancellation and failure paths, including cleanup.
Start with `uv run pytest tests/test_engine -q`.

## Trading

Follow the existing wallet binding, approval and signing flow. Keep secrets
and live wallets out of tests. Stub provider and chain calls and use
`FAST_KDF` from `tests/test_trading/conftest.py` for vault tests.
For changes that can trigger a write, verify that denied requests cannot
reach signing or submission. Start with `uv run pytest tests/test_trading -q`.

## Sandbox

Keep imports free of filesystem probes and subprocesses. Preserve each
enforcement layer. For policy changes cover both allowed and denied cases
and confirm denials prevent the underlying action. Stub external probes.
Start with `uv run pytest tests/test_sandbox -q`.
