import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const css = readFileSync('src/renderer/src/views/files/files.css', 'utf8').replace(
  /\/\*[\s\S]*?\*\//g,
  '',
)

/** The declarations of the first rule whose selector list includes `selector`. */
function rule(selector: string): string {
  for (const match of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selectors = match[1]!.split(',').map((s) => s.trim())
    if (selectors.includes(selector)) return match[2]!
  }
  return ''
}

describe('files.css', () => {
  it('rings a Markdown table or code block that takes focus like every other box', () => {
    for (const selector of ['.files-md__table:focus-visible', '.files-md pre:focus-visible']) {
      const block = rule(selector)
      expect(block, selector).toMatch(/outline:\s*2px solid var\(--ring\)/)
      expect(block, selector).toMatch(/outline-offset:\s*-2px/)
    }
  })

  it('keeps the filter’s clear button 16 px from Refresh: 8 inset + 6 margin + 2 gap', () => {
    expect(rule('.files-tree__head .mac-search')).toMatch(/margin-right:\s*6px/)
    expect(rule('.files-tree__clear')).not.toMatch(/margin-right/)
    expect(rule('.files-tree__head')).toMatch(/gap:\s*2px/)
  })

  it('hides the engine’s search cancel glyph: the filter has one clear control', () => {
    expect(rule('.files-tree__head .mac-search input::-webkit-search-cancel-button')).toMatch(
      /display:\s*none/,
    )
  })
})
