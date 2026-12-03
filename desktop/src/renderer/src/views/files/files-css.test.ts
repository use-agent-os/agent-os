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
  it('spans a state screen across both columns of a wide tab', () => {
    // At 640 px and up the tab is two columns (outline | file). A state
    // screen is its only child: without this it took the outline's 220–288 px
    // column and "Gateway off" sat at the left of the expanded sheet.
    expect(rule('.files > .wsp-state')).toMatch(/grid-column:\s*1 \/ -1/)
  })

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

  it('lets a breadcrumb shrink below its text to its own floor, and never to zero', () => {
    // Without an explicit min-width an item's automatic minimum is its whole
    // text: a long folder could not shrink and pushed the file off the trail.
    const item = rule('.files-crumbs li')
    expect(item).toMatch(
      /min-width:\s*calc\(var\(--crumb-min, 22px\) \+ var\(--crumb-chevron, 0px\)\)/,
    )
    expect(item).toMatch(/flex:\s*0 4 auto/)
    // Every item after the first carries its chevron (10 px, -1 px each side)…
    expect(rule('.files-crumbs li + li')).toMatch(/--crumb-chevron:\s*8px/)
    // …except the first folder in one pane, where the root and its chevron step aside.
    expect(rule('.files-crumbs li:nth-child(2)')).toMatch(/--crumb-chevron:\s*0px/)
    // The crumb fills its item with an ellipsis, at the same floor.
    const crumb = rule('.files-crumb')
    expect(crumb).toMatch(/min-width:\s*var\(--crumb-min, 22px\)/)
    expect(crumb).toMatch(/overflow:\s*hidden/)
    expect(crumb).toMatch(/text-overflow:\s*ellipsis/)
    expect(crumb).toMatch(/white-space:\s*nowrap/)
    // The file shrinks last; the root and the "…" crumb never do.
    expect(rule('.files-crumbs li:last-child')).toMatch(/flex-shrink:\s*1/)
    expect(rule('.files-crumbs li[data-more]')).toMatch(/flex-shrink:\s*0/)
    // Nothing runs off the panel.
    expect(rule('.files-crumbs ol')).toMatch(/min-width:\s*0/)
    expect(rule('.files-crumbs ol')).toMatch(/overflow:\s*hidden/)
  })

  it('hides the engine’s search cancel glyph: the filter has one clear control', () => {
    expect(rule('.files-tree__head .mac-search input::-webkit-search-cancel-button')).toMatch(
      /display:\s*none/,
    )
  })
})
