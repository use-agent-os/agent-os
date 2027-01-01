// Token contract (overhaul-control-ui D3, design-system spec): every declared
// text, control-boundary and focus pair meets its WCAG threshold in both themes.
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'

const tokensCss = readFileSync('src/web/styles/tokens.css', 'utf8')

type Theme = 'dark' | 'light'
type Tokens = Record<string, string>

const THEME_SELECTORS: Record<Theme, RegExp> = {
  dark: /:root,\s*:root\[data-theme='dark'\]\s*\{([^}]*)\}/,
  light: /:root\[data-theme='light'\]\s*\{([^}]*)\}/,
}

function parseTheme(css: string, theme: Theme): Tokens {
  const block = THEME_SELECTORS[theme].exec(css)?.[1]
  if (!block) throw new Error(`no ${theme} theme block`)
  const raw: Tokens = {}
  for (const match of block.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
    raw[match[1]!] = match[2]!.replace(/\/\*.*?\*\//g, '').trim()
  }
  const resolve = (value: string, depth = 0): string => {
    const ref = /^var\((--[\w-]+)\)$/.exec(value)
    if (!ref || depth > 4) return value
    return resolve(raw[ref[1]!] ?? value, depth + 1)
  }
  return Object.fromEntries(Object.entries(raw).map(([k, v]) => [k, resolve(v)]))
}

function luminance(hex: string): number {
  const m = /^#([0-9a-f]{6})$/i.exec(hex)
  if (!m) throw new Error(`not a #rrggbb colour: ${hex}`)
  const [r, g, b] = [0, 2, 4].map((i) => {
    const c = parseInt(m[1]!.slice(i, i + 2), 16) / 255
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi! + 0.05) / (lo! + 0.05)
}

const SURFACES = [
  '--surface-0',
  '--surface-1',
  '--surface-2',
  '--surface-3',
  '--surface-inset',
  '--surface-overlay',
]
// Controls and focus rings sit on the canvas, panes, cards, input wells and
// overlays; surface-3 is a hover/selected fill that never hosts a bare input
// boundary.
const CONTROL_SURFACES = SURFACES.filter((s) => s !== '--surface-3')
const TEXT_TOKENS = ['--text', '--text-muted', '--accent', '--ok', '--warn', '--danger', '--info']
const FILL_PAIRS: [string, string][] = [
  ['--accent-fg', '--accent'],
  ['--ok-fg', '--ok'],
  ['--warn-fg', '--warn'],
  ['--danger-fg', '--danger'],
  ['--info-fg', '--info'],
]

// Syntax-highlight colours on the code-block background (chat spec "Code
// block in light theme").
const CODE_TOKENS = [
  '--code-text',
  '--hl-keyword',
  '--hl-string',
  '--hl-number',
  '--hl-comment',
  '--hl-title',
  '--hl-attr',
  '--hl-builtin',
]

interface Violation {
  pair: string
  ratio: number
  min: number
}

function contractViolations(css: string, theme: Theme): Violation[] {
  const t = parseTheme(css, theme)
  const out: Violation[] = []
  const check = (fg: string, bg: string, min: number) => {
    const ratio = contrast(t[fg]!, t[bg]!)
    if (ratio < min) out.push({ pair: `${fg} on ${bg}`, ratio, min })
  }
  for (const fg of TEXT_TOKENS) for (const bg of SURFACES) check(fg, bg, 4.5)
  for (const fg of ['--border-control', '--ring'])
    for (const bg of CONTROL_SURFACES) check(fg, bg, 3)
  for (const [fg, bg] of FILL_PAIRS) check(fg, bg, 4.5)
  for (const fg of CODE_TOKENS) check(fg, '--code-bg', 4.5)
  return out
}

describe('design tokens', () => {
  for (const theme of ['dark', 'light'] as const) {
    it(`${theme} theme meets every WCAG pair`, () => {
      expect(contractViolations(tokensCss, theme)).toEqual([])
    })
  }

  it('declares the same token names in both themes', () => {
    expect(Object.keys(parseTheme(tokensCss, 'light')).sort()).toEqual(
      Object.keys(parseTheme(tokensCss, 'dark')).sort(),
    )
  })

  // In the dark theme the menu and the list pane are gradients: what stands on
  // them holds on every stop. A tint counts as it looks on the ground below it.
  const TEXT = 4.5
  const MARK = 3
  type Pair = [name: string, ink: string, min: number, tint?: string]
  const ON_MENU: Pair[] = [
    ['icon', '--rail-ink', MARK],
    ['icon under the pointer', '--rail-hover-ink', MARK, '--rail-hover'],
    ['marked item', '--accent', MARK, '--rail-current'],
    ['New session on the menu', '--accent', MARK],
    ['focus ring', '--ring', MARK],
    ...['--ok', '--warn', '--danger', '--text-muted'].map((tone): Pair => [
      `status dot ${tone}`,
      tone,
      MARK,
    ]),
  ]
  const ON_FILL: [string, string, string, number][] = [
    ['the plus of New session', '--accent-fg', '--accent', MARK],
    ['tooltip', '--accent-fg', '--accent', TEXT],
    ['badge', '--badge-ink', '--badge-bg', TEXT],
  ]
  const ON_PANE: Pair[] = [
    ['title', '--text', TEXT],
    ['second line', '--text-muted', TEXT],
    ['open title', '--accent', TEXT, '--row-current'],
    ['second line of the open one', '--text-muted', TEXT, '--row-current'],
  ]

  /** Two solid colours mixed, *part* of the first. */
  const mix = (a: string, b: string, part: number) =>
    `#${[1, 3, 5]
      .map((i) => {
        const [x, y] = [a, b].map((c) => parseInt(c.slice(i, i + 2), 16))
        return Math.round(x! * part + y! * (1 - part))
          .toString(16)
          .padStart(2, '0')
      })
      .join('')}`

  function reader(css: string, theme: Theme) {
    const shared = /\/\* Theme-independent scales\. \*\/\s*:root\s*\{([^}]*)\}/.exec(css)![1]!
    const raw = parseTheme(css, theme)
    const value = (name: string) =>
      raw[name] ?? new RegExp(`${name}:\\s*([^;]+);`).exec(shared)?.[1] ?? name
    /** `rgb(r g b / a)` laid over a solid colour. */
    const over = (tint: string, ground: string) => {
      const [r, g, b, alpha] = value(tint)
        .match(/[\d.]+/g)!
        .map(Number)
      const mixed = [r!, g!, b!].map((c, i) => {
        const below = parseInt(ground.slice(1 + 2 * i, 3 + 2 * i), 16)
        return Math.round(c * alpha! + below * (1 - alpha!))
      })
      return `#${mixed.map((c) => c.toString(16).padStart(2, '0')).join('')}`
    }
    return { value, over }
  }

  function groundViolations(css: string, theme: Theme): string[] {
    const { value, over } = reader(css, theme)
    const out: string[] = []
    const check = (what: string, ink: string, ground: string, min: number) => {
      const ratio = contrast(value(ink), ground)
      if (ratio < min) out.push(`${what}: ${ratio.toFixed(2)} on ${ground}`)
    }
    for (const [ground, pairs] of [
      ['--rail-bg', ON_MENU],
      ['--pane-bg', ON_PANE],
    ] as const) {
      const stops = value(ground).match(/#[0-9a-f]{6}/gi)
      if (!stops) throw new Error(`no colour in ${ground}`)
      for (const stop of stops) {
        for (const [what, ink, min, tint] of pairs) {
          check(what, ink, tint ? over(tint, stop) : stop, min)
        }
      }
    }
    for (const [what, ink, fill, min] of ON_FILL) check(what, ink, value(fill), min)
    return out
  }

  // A button has no outline: its label and its icon are what is recognised, so they
  // hold on its fill wherever it lies. Grounds: every surface, the panels' stops, and
  // strips tinted with a tone over the page, a card and a raised one.
  const SOFT: Pair[] = [
    ['neutral', '--text', TEXT, '--btn-soft'],
    ['neutral, hover and open', '--text', TEXT, '--btn-soft-hover'],
    ['refuse', '--danger-soft-fg', TEXT, '--danger-soft'],
    ['refuse, hover', '--danger-soft-fg', TEXT, '--danger-soft-hover'],
    ['ghost', '--text', TEXT],
    ['quiet icon', '--text-muted', MARK, '--btn-soft'],
    ['quiet icon, hover', '--text-muted', MARK, '--btn-soft-hover'],
  ]
  // The composer's and the header's chips have a quieter label; they lie on the
  // panel and on the page only.
  const CHIP: Pair[] = [
    ['chip', '--text-muted', TEXT, '--btn-soft'],
    ['chip, action', '--accent', TEXT, '--btn-soft'],
  ]
  const SOLID: [string, string, string, number][] = [
    ['primary', '--accent-fg', '--accent', TEXT],
    ['primary, hover', '--accent-fg', '--accent-hover', TEXT],
    ['delete', '--danger-fg', '--danger', TEXT],
    ['switched on', '--accent', '--accent-soft', TEXT],
    ['choice of a segmented control', '--text', '--segment', TEXT],
  ]

  function buttonViolations(css: string, theme: Theme): string[] {
    const { value, over } = reader(css, theme)
    const pane = value('--pane-bg').match(/#[0-9a-f]{6}/gi)!
    const strips = ['--warn', '--danger', '--accent', '--info'].flatMap((tone) =>
      ['--surface-0', '--surface-1', '--surface-2'].map((s) => mix(value(tone), value(s), 0.1)),
    )
    const everywhere = [...SURFACES.map(value), ...pane, ...strips]
    const out: string[] = []
    const check = (what: string, ink: string, ground: string, min: number) => {
      const ratio = contrast(value(ink), ground)
      if (ratio < min) out.push(`${what}: ${ratio.toFixed(2)} on ${ground}`)
    }
    for (const [pairs, grounds] of [
      [SOFT, everywhere],
      [CHIP, [value('--surface-0'), ...pane]],
    ] as const) {
      for (const ground of grounds) {
        for (const [what, ink, min, tint] of pairs) {
          check(what, ink, tint ? over(tint, ground) : ground, min)
        }
      }
    }
    for (const [what, ink, fill, min] of SOLID) check(what, ink, value(fill), min)
    return out
  }

  it.each(['dark', 'light'] as const)(
    'every button can be read wherever it lies, %s theme',
    (theme) => {
      expect(buttonViolations(tokensCss, theme)).toEqual([])
      // Without its own ink, the red of the text tokens is too weak on a red fill.
      const broken = tokensCss.replace(
        /--danger-soft-fg: #\w+;/g,
        '--danger-soft-fg: var(--danger);',
      )
      expect(buttonViolations(broken, theme).join()).toMatch(/refuse, hover: /)
    },
  )

  it.each(['dark', 'light'] as const)(
    'a button shows its hover and its pressed state, %s theme',
    (theme) => {
      const { value, over } = reader(tokensCss, theme)
      for (const [rest, used] of [
        ['--btn-soft', '--btn-soft-hover'],
        ['--danger-soft', '--danger-soft-hover'],
      ]) {
        const ground = value('--surface-1')
        expect(contrast(over(rest!, ground), over(used!, ground))).toBeGreaterThan(1.05)
        expect(contrast(over(rest!, ground), ground)).toBeGreaterThan(1.1)
      }
    },
  )

  // A field lies on the page, in a box, in a dialog and in a well of each of them; a well
  // holds text of its own, in every tone.
  function fieldViolations(css: string, theme: Theme): string[] {
    const { value, over } = reader(css, theme)
    const bare = [
      ...['--surface-0', '--surface-1', '--surface-overlay'].map(value),
      ...value('--pane-bg').match(/#[0-9a-f]{6}/gi)!,
    ]
    const wells = bare.map((ground) => over('--well', ground))
    const out: string[] = []
    const check = (what: string, ink: string, ground: string, min: number) => {
      const ratio = contrast(value(ink), ground)
      if (ratio < min) out.push(`${what}: ${ratio.toFixed(2)} on ${ground}`)
    }
    for (const ground of [...bare, ...wells]) {
      for (const fill of ['--field', '--field-hover']) {
        check(`text in ${fill}`, '--text', over(fill, ground), TEXT)
        check(`hint in ${fill}`, '--field-hint', over(fill, ground), TEXT)
        check(`icon in ${fill}`, '--text-muted', over(fill, ground), MARK)
      }
    }
    for (const ink of TEXT_TOKENS)
      for (const ground of wells) check(`${ink} in a well`, ink, ground, TEXT)
    return out
  }

  it.each(['dark', 'light'] as const)(
    'a field and a well can be read wherever they lie, %s theme',
    (theme) => {
      expect(fieldViolations(tokensCss, theme)).toEqual([])
      const { value, over } = reader(tokensCss, theme)
      for (const ground of ['--surface-0', '--surface-1', '--surface-overlay'].map(value)) {
        // One sees where to type: a field stands out more than the button beside it.
        const step = contrast(over('--field', ground), ground)
        expect(step).toBeGreaterThan(1.2)
        expect(step).toBeGreaterThan(contrast(over('--btn-soft', ground), ground))
      }
      // Muted text is too weak on a field under the pointer: that is why the hint has an ink.
      const broken = tokensCss.replace(/--field-hint: #\w+;/g, '--field-hint: var(--text-muted);')
      expect(fieldViolations(broken, theme).join()).toMatch(/hint in --field-hover: /)
    },
  )

  // The conversation: code is a well on the page or in a box, and in one's own message it
  // has the ground of the page; what is said stands on the tint of that message, on a
  // well in a quiet box and on the tints of a warning and an error.
  function threadViolations(css: string, theme: Theme): string[] {
    const { value, over } = reader(css, theme)
    const page = value('--surface-0')
    const quiet =
      value('--quiet-box') === value('--well') ? over('--well', page) : value('--quiet-box')
    const boxes = [quiet, ...value('--pane-bg').match(/#[0-9a-f]{6}/gi)!]
    // At its strongest the wash at the top of a page.
    const washed = over(/rgb\([^)]*\)/.exec(value('--canvas-atmosphere'))![0], page)
    const wells = [page, washed, ...boxes].map((ground) => over('--well', ground))
    const out: string[] = []
    const check = (what: string, ink: string, ground: string, min: number) => {
      const ratio = contrast(value(ink), ground)
      if (ratio < min) out.push(`${what} ${ink}: ${ratio.toFixed(2)} on ${ground}`)
    }
    for (const ink of CODE_TOKENS)
      for (const ground of [...wells, page, value('--well-solid')]) check('code', ink, ground, TEXT)
    const mine = over('--rail-current', page)
    for (const ground of [mine, over('--btn-soft', mine)])
      check('my message', '--text', ground, TEXT)
    check('link in my message', '--accent', mine, TEXT)
    for (const ground of wells) check('well', '--text-muted', ground, TEXT)
    for (const tone of ['--warn', '--danger'])
      for (const ground of [page, ...boxes]) {
        const tint = mix(value(tone), ground, tone === '--danger' ? 0.07 : 0.1)
        check(`on ${tone}`, '--text-muted', tint, TEXT)
        check('icon', tone, tint, MARK)
      }
    check(
      'the mark of the stage',
      '--accent',
      value(theme === 'dark' ? '--accent-soft' : '--surface-1'),
      MARK,
    )
    return out
  }

  it.each(['dark', 'light'] as const)(
    'a conversation can be read on each of its grounds, %s theme',
    (theme) => {
      expect(threadViolations(tokensCss, theme)).toEqual([])
      // One's own message is told from the page, and from a box, at a glance.
      const { value, over } = reader(tokensCss, theme)
      const mine = over('--rail-current', value('--surface-0'))
      expect(contrast(mine, value('--surface-0'))).toBeGreaterThan(1.15)
      const broken = tokensCss.replace(/--hl-comment: #\w+;/g, '--hl-comment: #7c8490;')
      expect(threadViolations(broken, theme).join()).toMatch(/code --hl-comment: /)
    },
  )

  it.each(['dark', 'light'] as const)(
    'the menu and the list pane can be read on all of their ground, %s theme',
    (theme) => expect(groundViolations(tokensCss, theme)).toEqual([]),
  )

  it('the menu follows the theme: the light one has no dark ground', () => {
    expect(parseTheme(tokensCss, 'light')['--rail-bg']).toBe('#ffffff')
    const dark = /--rail-bg: (linear-gradient[^;]+);/.exec(tokensCss)![1]!
    const broken = tokensCss.replace('--rail-bg: var(--pane-bg);', `--rail-bg: ${dark};`)
    expect(broken).not.toBe(tokensCss)
    expect(groundViolations(broken, 'light').join()).toMatch(/icon: .*marked item: /)
    // Nor by another way: the menu takes no theme's block, and its rules no colour of their own.
    expect(tokensCss).not.toMatch(/\.rail\b/)
    const shellCss = readFileSync('src/web/styles/shell.css', 'utf8')
    const rules = [...shellCss.matchAll(/^\.rail[^{]*\{([^}]*)\}/gm)]
    expect(rules.length).toBeGreaterThan(8)
    for (const [rule, body] of rules)
      expect(body, rule).not.toMatch(/#[0-9a-f]{3}|\b(rgb|hsl)a?\(/i)
    expect(shellCss).toMatch(
      /^\.rail-tip \{[^}]*background: var\(--accent\);\s*color: var\(--accent-fg\);/m,
    )
  })

  it('uses lime on dark and olive on light as the accent', () => {
    expect(parseTheme(tokensCss, 'dark')['--accent']).toBe('#ccff00')
    expect(parseTheme(tokensCss, 'light')['--accent']).toBe('#4d6600')
  })

  it('fails when one token drops below its threshold', () => {
    const broken = tokensCss.replace('--text-muted: #5b616b;', '--text-muted: #a0a4aa;')
    expect(broken).not.toBe(tokensCss)
    const violations = contractViolations(broken, 'light')
    expect(violations.map((v) => v.pair)).toContain('--text-muted on --surface-0')
    const ring = tokensCss.replace('--border-control: #68707b;', '--border-control: #3a3f46;')
    expect(
      contractViolations(ring, 'dark').some((v) => v.pair.startsWith('--border-control')),
    ).toBe(true)
  })

  it('defines the three text-size scales', () => {
    expect(tokensCss).toMatch(/\[data-text-size='small'\]\s*\{\s*--text-scale:\s*0\.93/)
    expect(tokensCss).toMatch(/\[data-text-size='large'\]\s*\{\s*--text-scale:\s*1\.1/)
  })
})
