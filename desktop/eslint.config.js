import tseslint from 'typescript-eslint'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'

/**
 * The desktop shares logic with the web console (frontend/src, the `@/`
 * alias), never its interface: AGENTS.md, desktop/README.md. These keep a
 * web component or a web stylesheet from slipping in and making the app
 * look like the console in a browser.
 */
const CONSOLE_BOUNDARY = [
  {
    group: [
      '@/web',
      '@/web/**',
      '**/frontend/src/web',
      '**/frontend/src/web/**',
      // The test helpers that load it.
      '@/test/render-web',
      '@/test/web-chat',
      '@/test/web-change',
      '@/test/web-github',
      '@/test/web-shell',
    ],
    message:
      'frontend/src/web is the web console: the desktop shares logic, never UI. Use the shared module under @/lib, @/views or @/stores, or build the component in the desktop.',
  },
  {
    group: ['@/**/*.css', '**/frontend/src/**/*.css'],
    message:
      'A frontend stylesheet would make the desktop look like the web console. The desktop styles the shared markup in its own stylesheets.',
  },
]

export default tseslint.config(
  ...tseslint.configs.recommended,
  {
    files: ['src/**/*.{ts,tsx}'],
    rules: {
      '@typescript-eslint/no-explicit-any': 'error',
    },
  },
  {
    files: ['src/renderer/**/*.{ts,tsx}'],
    plugins: { 'react-hooks': reactHooks, 'react-refresh': reactRefresh },
    rules: {
      ...reactHooks.configs.recommended.rules,
    },
  },
  {
    // The renderer must never import Node/Electron APIs directly: everything
    // crosses the bridge through the typed `window.agentos` preload surface.
    // And it shares the console's logic, never its looks: nothing from the web
    // console's own tree, and no frontend stylesheet (CONSOLE_BOUNDARY).
    files: ['src/renderer/**/*.{ts,tsx}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          paths: [
            { name: 'electron', message: 'Use window.agentos (preload bridge) instead.' },
            { name: 'node:fs', message: 'Renderer has no filesystem access.' },
            { name: 'node:child_process', message: 'Renderer cannot spawn processes.' },
          ],
          patterns: [
            { group: ['../main/*', '@/../main/*'], message: 'The renderer cannot reach main.' },
            ...CONSOLE_BOUNDARY,
          ],
        },
      ],
    },
  },
  {
    // Tests run in Node, not in the renderer: a test may read a source file
    // off disk to assert a contract the two halves of it cannot see. The
    // console boundary still holds: a test of a desktop view renders the
    // desktop's components, not the web console's.
    files: ['src/renderer/**/*.test.{ts,tsx}'],
    rules: {
      'no-restricted-imports': ['error', { patterns: CONSOLE_BOUNDARY }],
    },
  },
)
