# Desktop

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

Run both desktop checks in the [quality gate](../docs/development/quality-gates.md).
Changes to shared frontend files also require the frontend check.
Desktop release workflow edits alone are covered by actionlint and `tests/test_ci`.

- Not part of the Python wheel or `build_control_ui.py`; packaging is
  `cd desktop && npm run package:mac`.
- The renderer must never import `electron` or Node APIs; everything crosses
  the typed `window.agentos` bridge defined in `desktop/src/shared/ipc.ts`.
