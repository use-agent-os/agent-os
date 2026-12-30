import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const read = (name: string) =>
  readFileSync(`src/renderer/src/views/github/${name}`, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
const css = read('github.css')
const review = read('review.css')

/** The declarations of the first rule for *selector*. */
function rule(selector: string, sheet = css): string {
  for (const match of sheet.matchAll(/([^{}]+)\{([^{}]*)\}/g))
    if (match[1]!.trim().replace(/\s+/g, ' ') === selector) return match[2]!
  return ''
}

describe('github.css', () => {
  it('takes every colour from the palette', () => {
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    // The shadow of a sheet, as every other one of the app has it.
    expect(css.match(/\brgba?\([^)]*\)/g)).toEqual(['rgba(0, 0, 0, 0.38)'])
    expect(css).not.toMatch(/\b(?:hsl|hsla|oklch)\(/)
  })

  it('follows the width of its own column, not the window', () => {
    expect(rule('.ghv')).toMatch(/container:\s*ghv \/ inline-size/)
    expect(css).not.toMatch(/@media[^{]*width/)
  })

  it('draws the marks of the shared code: one for a hidden character, a box for each line', () => {
    expect(rule('.gr-mark')).toMatch(/color:\s*var\(--warn\)/)
    expect(rule('.gr-row')).toMatch(/display:\s*block/)
    expect(rule('.gr-row')).toMatch(/overflow:\s*clip/)
  })

  it('sets the reason in "Needs you" apart from the title, and nothing else of the row', () => {
    expect(rule("[data-stage='needs_you'] .ghv-why__reason")).toMatch(/color:\s*var\(--warn\)/)
    expect(rule('.ghv-why')).not.toMatch(/color/)
  })

  it('has no blur behind the dialog when transparency is reduced', () => {
    expect(rule("html[data-transparency='reduced'] .ghv-alert__overlay")).toMatch(
      /backdrop-filter:\s*none/,
    )
  })

  it('lets the dialog scroll in a low window', () => {
    expect(rule('.ghv-alert')).toMatch(/max-height:\s*100%/)
    expect(rule('.ghv-alert')).toMatch(/overflow-y:\s*auto/)
  })
})

describe('review.css', () => {
  it('takes every colour from the palette and follows the width of its own column', () => {
    expect(review).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(review).not.toMatch(/\b(?:rgb|rgba|hsl|hsla|oklch)\(/)
    expect(review).not.toMatch(/@media[^{]*width/)
  })

  it('draws what somebody else wrote inside its own line and name', () => {
    const clipped = [...review.matchAll(/([^{}]+)\{\s*overflow:\s*clip;\s*\}/g)][0]![1]
    for (const one of ['.ghr-line', '.ghr-path', '.ghr-title', '.ghr-file__notes > li', 'code'])
      expect(clipped).toContain(one)
  })

  it('sets it apart as a quote over its whole length, with its name on top', () => {
    expect(rule('.ghr-quote', review)).toMatch(/border-left:\s*3px solid/)
    expect(rule("[data-area='texts'] .ghr-text-block__name", review)).toMatch(/position:\s*sticky/)
  })
})
