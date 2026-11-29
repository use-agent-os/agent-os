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
  it('hides the engine’s search cancel glyph: the filter has one clear control', () => {
    expect(rule('.files-tree__head .mac-search input::-webkit-search-cancel-button')).toMatch(
      /display:\s*none/,
    )
  })
})
