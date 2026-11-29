import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { COLOR_TOKEN_KEYS } from '~/theme/palettes'

const css = readFileSync('src/renderer/src/views/browser/browser.css', 'utf8')
const tokens = readFileSync('src/renderer/src/theme/tokens.css', 'utf8')
const panel = readFileSync('src/renderer/src/views/workspace/workspace-panel.css', 'utf8')

// The Browser tab's stylesheet is drawn with the app's own tokens only
// (design-ui.md section 2): no new token, no colour of its own.
describe('browser.css', () => {
  it('uses only palette tokens, tokens.css properties and the panel aliases', () => {
    const defined = new Set<string>(COLOR_TOKEN_KEYS)
    for (const source of [tokens, panel, css]) {
      for (const match of source.matchAll(/(--[a-z0-9-]+)\s*:/g)) defined.add(match[1]!.slice(2))
    }
    const used = [...css.matchAll(/var\((--[a-z0-9-]+)/g)].map((m) => m[1]!.slice(2))
    expect(used.length).toBeGreaterThan(0)
    expect(used.filter((name) => !defined.has(name))).toEqual([])
  })

  it('owns `.bv-*` only', () => {
    const selectors = css
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/@keyframes[^{]*\{(?:[^{}]*\{[^}]*\})*[^}]*\}/g, '')
      .replace(/@(?:media|container)[^{]*\{/g, '')
      .match(/[^{}]+(?=\{)/g)!
      .map((s) => s.trim())
      .filter(Boolean)
    for (const selector of selectors) {
      for (const part of selector.split(',')) {
        const classes = part.match(/\.[a-z][\w-]*/g) ?? []
        expect(classes.length, part).toBeGreaterThan(0)
        // Every rule is anchored on a Browser tab class; app classes
        // (`.mac-input`, `.mac-light`) appear only inside one.
        expect(
          classes.some((c) => c.startsWith('.bv')),
          part,
        ).toBe(true)
      }
    }
  })

  it('lets a state in the stage fill it, so the state screen centres itself', () => {
    const block = css.match(/\.bv-stage\[data-state\]\s*\{([^}]*)\}/)?.[1] ?? ''
    expect(block).toMatch(/display:\s*flex/)
    expect(block).toMatch(/align-items:\s*stretch/)
  })

  it('gives the footer’s page size segments at least 30 px each', () => {
    const block = panel.match(/\.wsp-seg\[data-size='sm'\] button\s*\{([^}]*)\}/)?.[1] ?? ''
    expect(block).toMatch(/min-width:\s*30px/)
  })

  it('carries no colour literal beyond black and white in shadows and masks, and the light shadow ink', () => {
    const literals = css.replace(/\/\*[\s\S]*?\*\//g, '').match(/#[0-9a-f]{3,8}\b|rgba?\([^)]*\)/gi)
    expect(new Set(literals)).toEqual(
      new Set(['#000', 'rgba(0, 0, 0, 0.3)', 'rgba(18, 20, 15, 0.12)']),
    )
  })
})
