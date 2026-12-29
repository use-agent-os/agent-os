# Web console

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
  requires both desktop checks in the [quality gate](../docs/development/quality-gates.md).
  Put new web UI under `web/`. Keep legacy desktop code in `views/`.
- `frontend/src/lib/github/` holds the logic of GitHub work for the web console and
  the desktop: what is read, the words, the marks for hidden characters and the
  rules for deciding on a change. Each app draws it itself.
- eslint keeps `@/web/**` out of everything beside `src/web`; three test helpers
  are named exceptions. `src/lib` also takes no router and no stylesheet. Tests of
  shared code use `@/test/fake-rpc`, `github-work` and `github-change`, which load
  nothing of the web console.
- `node frontend/scripts/ui-closure.mjs` lists files neither the web console
  nor the desktop reaches; when removing unreachable code, remove its tests in the same change.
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
- For local development use an isolated state directory per the [root rules](../AGENTS.md#safety).
  Run `uv run agentos gateway run` and `npm --prefix frontend run dev`
  (Vite proxies `/ws` and `/control/api` to the gateway).
