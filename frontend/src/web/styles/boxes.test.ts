// A page has one look for what it is made of (base.css): `.box`, `.well` and `.field`.
// Its stylesheet and its markup draw none of their own, with an edge or a shadow.
import { globSync, readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const read = (file: string) => readFileSync(file, 'utf8')
const bare = (css: string) => css.replace(/\/\*[\s\S]*?\*\//g, '')
const base = bare(read('src/web/styles/base.css'))
/** The declarations of the rule whose selector list has *selector*. */
const rule = (css: string, selector: string) => {
  for (const [, list, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g))
    if (list!.split(/,\s*\n/).some((one) => one.trim() === selector)) return body!
  throw new Error(`no rule for ${selector}`)
}

const SHEETS = globSync('src/web/styles/{page-*,settings,setup-proposal,overview}.css')
// The chat has its own, in its own stylesheets.
const MARKUP = globSync('src/web/{features,shell,components}/**/*.tsx').filter(
  (file) => !/\.test\.tsx$|[\\/]features[\\/]chat[\\/]/.test(file),
)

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
      expect(body).toContain('outline: 1px solid transparent')
    }
  })

  it('no stylesheet of a page raises or frames anything by itself', () => {
    expect(SHEETS.length).toBeGreaterThan(9)
    for (const sheet of SHEETS)
      expect(bare(read(sheet)), sheet).not.toMatch(/--(elevation|shadow)-card|--inset-shadow/)
  })

  it('no page writes the classes of an old box or an old field', () => {
    expect(MARKUP.length).toBeGreaterThan(100)
    for (const file of MARKUP) {
      const source = read(file)
      expect(source, file).not.toMatch(
        /border border-border bg-(surface-[123]|surface-inset|card)\b/,
      )
      expect(source, file).not.toMatch(/shadow-(card|inset)\b/)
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
