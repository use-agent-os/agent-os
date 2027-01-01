// A page has one look for what it is made of (base.css): `.box`, `.well` and `.field`.
// Its stylesheet and its markup draw none of their own, with an edge or a shadow.
import { globSync, readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const read = (file: string) => readFileSync(file, 'utf8')
const bare = (css: string) => css.replace(/\/\*[\s\S]*?\*\//g, '')
const base = bare(read('src/web/styles/base.css'))
/** The declarations of the rule whose selector list has *selector*. */
const rule = (css: string, selector: string) => {
  for (const [, list, body] of css.matchAll(/([^{}]+)\{((?:[^{}]|&[^{}]*\{[^{}]*\})*)\}/g))
    if (list!.split(/,\s*\n/).some((one) => one.trim() === selector)) return body!
  throw new Error(`no rule for ${selector}`)
}

// The tokens are only named in theirs.
const SHEETS = globSync('src/web/styles/*.css').filter((file) => !/[\\/]tokens\.css$/.test(file))
/** Who has an edge with a ground or a shadow all the same, and why. */
const OWN_LOOK = {
  ".ws-panel:is([data-presentation='expanded'], [data-presentation='takeover'])":
    'floats: the side panel over the conversation',
  '.sx-bulk': 'floats: the bar for selected sessions',
  '.set-search-results': 'floats: drops over the menu of Settings',
  '.set-savebar-inner': 'floats: the save bar',
  '.set-restart-dock > .set-notice': 'floats: takes the place of the save bar',
  '.gr-standing[data-newer-there] > .gr-notice': 'floats: stays in view over the files',
  '.approval-tray': 'floats: the requests over every page',
  '.set-stepper-dot': 'no box: the mark of a step',
  '.hm-ring-fill': 'no box: the light of a figure on Home',
  '.ib-done-ring': 'no box: the light of the empty Inbox',
  '.sp-untrusted': "says something: dashed, the words are the agent's own",
}
/** No boxes: a dot or a mark with a ring round it, which is a shadow to CSS. */
const RINGED = [
  '.am-lane-dot',
  '.am-lane:first-child .am-tick:first-child',
  '.hm-day > span',
  '.ib-group-dot',
  ".set-row[data-dirty='true'] > .set-row-label::after",
  '.set-search-results mark',
  '.sx-tile[data-live]',
  '.ws-live-dot[data-live]',
  '.ws-subagent-badge',
  ".ws-subagent-badge[data-status='queued']",
  ".ws-subagent-badge[data-status='running']",
  ".ws-subagent-badge[data-status='running']::after",
  'to', // the keyframe of that ring
  "[aria-current='step'] .set-stepper-dot",
]
/** The field's ring is round the composer's whole panel; the Session tab has the focus
 *  only from a script, when the row that had it is gone. */
const RING_ELSEWHERE = ['.chat-composer-input', '.ws-session']
const MARKUP = globSync('src/web/{features,shell,components}/**/*.tsx').filter(
  (file) => !/\.test\.tsx$/.test(file),
)

/** What is a box or a well: the names in the rule of `.box`, and those that stand beside
 *  `box` or `well` in the markup. Their ground is not in their own rule. */
const SURFACES = new Set(
  base
    .slice(base.indexOf('.box,'), base.indexOf('{', base.indexOf('.box,')))
    .match(/[\w-]+/g)!
    .concat(
      MARKUP.flatMap((file) => [...read(file).matchAll(/(['"`])((?:(?!\1)[^\n])*)\1/g)])
        .map(([, , text]) => text!.split(/\s+/))
        .filter((names) => names.includes('box') || names.includes('well'))
        .flat(),
    ),
)
/** Whether a rule of *list* is about one of them itself, not about what lies in it. */
const isSurface = (list: string) =>
  list.split(',').some((one) => {
    const subject = one
      .trim()
      .split(/[\s>+~]+(?![^(]*\))/)
      .at(-1)!
    return [...subject.replace(/::.*/, '').matchAll(/\.([\w-]+)/g)].some(([, n]) =>
      SURFACES.has(n!),
    )
  })

/** A value without what stands in brackets, so that its commas part its layers. */
const flat = (value: string): string => {
  const next = value.replace(/\([^()]*\)/g, '')
  return next === value ? value : flat(next)
}

describe('boxes, wells and fields', () => {
  it('a box and a well are a ground with a round corner, without an edge or a shadow', () => {
    for (const [selector, radius] of [
      ['.box', '--box-radius'],
      ['.well', '--radius-well'],
    ] as const) {
      const body = rule(base, selector)
      expect(body).toContain(`border-radius: var(${radius})`)
      expect(body).not.toMatch(/\bborder:|shadow/)
      // Forced colours have no ground: they draw this line.
      expect(body).toMatch(/&:not\(:focus-visible\) \{\s*outline: 1px solid transparent/)
      // Only there: on one that has the focus it would take the ring away.
      expect(body.replace(/&[^{}]*\{[^{}]*\}/g, '')).not.toContain('outline')
    }
  })

  it('no stylesheet takes the focus ring from what has the focus', () => {
    // `:focus-visible` is in the base layer: an outline of any other rule wins over it.
    const draws = /outline:\s*(none|0|[^;]*transparent)/
    for (const sheet of SHEETS)
      for (const [, list, body] of bare(read(sheet)).matchAll(/([^{}]+)\{([^{}]*)\}/g))
        if (draws.test(body!) && !RING_ELSEWHERE.includes(list!.trim()))
          expect(list, sheet).toMatch(/focus/)
  })

  it('no stylesheet frames or raises anything by itself', () => {
    expect(SHEETS.length).toBeGreaterThan(12)
    // From the rule in base.css, and from the markup.
    expect([...SURFACES]).toEqual(expect.arrayContaining(['us-panel', 'sp-card']))
    expect([...SURFACES]).toEqual(expect.arrayContaining(['chat-card', 'chat-well', 'ws-panel']))
    const own = SHEETS.flatMap((sheet) =>
      [...bare(read(sheet)).matchAll(/([^{}]+)\{([^{}]*)\}/g)]
        .filter(([, list, body]) => {
          // One of a system colour is for forced colours, which draw no ground.
          const edge =
            /(^|[\s;])(border|outline):\s*[\d.]+px (solid|dashed) (?!transparent|CanvasText|Highlight)/.test(
              body!,
            ) ||
            // A ring drawn inwards is the same line.
            /box-shadow:\s*inset 0 0 0 [\d.]+px/.test(body!)
          const ground =
            /background(-color)?:[^;]*--(surface-|well|box-bg|quiet-box|pane-bg|rail-current)/.test(
              body!,
            )
          const shadow = flat(/box-shadow:([^;]+)/.exec(body!)?.[1] ?? 'none')
            .split(',')
            .some((layer) => !/^(none|inset .*)$/s.test(layer.trim()))
          // By its token wherever that stands, or as a glow.
          const raised =
            /--inset-shadow|--highlight|--(elevation|shadow)-(?!color)|drop-shadow|text-shadow/.test(
              body!,
            )
          const focus = /:focus/.test(list!.replace(/:not\([^)]*\)/g, ''))
          return (edge && !focus && (ground || isSurface(list!))) || shadow || raised
        })
        .map(([, selector]) => selector!.trim()),
    )
    // Nor is anything here that does so no more.
    expect(own.sort()).toEqual([...Object.keys(OWN_LOOK), ...RINGED].sort())
  })

  it('no page writes the classes of an old box or an old field', () => {
    expect(MARKUP.length).toBeGreaterThan(100)
    for (const file of MARKUP) {
      const source = read(file)
      // In any order, as long as they are in one string.
      for (const [text, , classes] of source.matchAll(/(['"`])((?:(?!\1)[^\n])*)\1/g)) {
        const has = (one: RegExp) => classes!.split(/\s+/).some((name) => one.test(name))
        const box =
          has(/^border$/) &&
          has(/^border-border(-strong)?$/) &&
          has(/^bg-(surface-([0-3]|inset)|card)(\/\d+)?$/)
        // A key of the keyboard is drawn as one.
        if (!file.endsWith('kbd.tsx')) expect(box, `${file}: ${text}`).toBe(false)
      }
      expect(source, file).not.toMatch(/shadow-(card|inset|highlight)\b/)
      // The switch keeps the edge: it is what tells an open one from the page.
      if (!file.endsWith('switch.tsx')) expect(source, file).not.toContain('border-border-control')
    }
  })

  it('a field shows each of its states by more than a tint', () => {
    expect(rule(base, ':is(.field, .ws-field)')).toMatch(/background-color: var\(--field\)/)
    expect(rule(base, ':is(.field, .ws-field):disabled')).toMatch(
      /border: 1px dashed var\(--border-control\);\s*background: none/,
    )
    expect(rule(base, ".field[aria-invalid='true']")).toContain('border-color: var(--danger)')
    expect(rule(base, ':is(.field, .ws-field):focus-visible')).toContain('outline: 2px solid')
    expect(base).toMatch(
      /prefers-contrast: more\) \{\s*:is\(\.field, \.ws-field\) \{\s*border-color: var\(--border-control\)/,
    )
  })
})
