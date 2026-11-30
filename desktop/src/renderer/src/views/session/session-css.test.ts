import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const source = readFileSync('src/renderer/src/views/session/session.css', 'utf8')
const css = source.replace(/\/\*[\s\S]*?\*\//g, '')

/** The declarations of the first rule whose selector list includes `selector`. */
function rule(selector: string, within: string = css): string {
  for (const match of within.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const whole = match[1]!.trim().replace(/\s+/g, ' ')
    const selectors = whole.split(',').map((s) => s.trim())
    // A selector with a comma of its own (`:is(a, b)`) is matched whole.
    if (whole === selector || selectors.includes(selector)) return match[2]!
  }
  return ''
}

/** The body of the first `@media (prefers-reduced-motion: reduce)` block. */
function reducedMotion(): string {
  const at = css.indexOf('@media (prefers-reduced-motion: reduce)')
  expect(at).toBeGreaterThan(-1)
  const open = css.indexOf('{', at)
  let depth = 0
  for (let i = open; i < css.length; i += 1) {
    if (css[i] === '{') depth += 1
    else if (css[i] === '}' && (depth -= 1) === 0) return css.slice(open + 1, i)
  }
  return ''
}

describe('session.css', () => {
  it('pulses a ring from the running badge, and from no other', () => {
    expect(rule(".sv-badge[data-status='running']::after")).toMatch(
      /animation:\s*sv-badge-ping [\d.]+s ease-out infinite/,
    )
    expect(css.match(/animation:\s*sv-badge-ping/g)).toHaveLength(1)
    // Nothing on an avatar moves.
    expect(rule('.sv-avatar')).not.toMatch(/animation|transition/)
  })

  it('drops the ring under reduced motion and leaves the solid disk: status, not motion', () => {
    const reduced = reducedMotion()
    const ring = rule(".sv-badge[data-status='running']::after", reduced)
    expect(ring).toMatch(/display:\s*none/)
    expect(ring).toMatch(/animation:\s*none/)
    expect(rule(".sv-bar [data-spinning='true'] svg", reduced)).toMatch(/animation:\s*none/)
    // The disk itself is not animated, so it stays as it is.
    expect(rule(".sv-badge[data-status='running']")).toMatch(/background:\s*var\(--primary\)/)
    expect(rule(".sv-badge[data-status='running']")).not.toMatch(/animation/)
  })

  it('rings a focused row, file and diff like the Files tab does', () => {
    for (const selector of [
      '.sv-row:focus-visible',
      '.sv-more:focus-visible',
      '.sv-diff:focus-visible',
    ]) {
      const block = rule(selector)
      expect(block, selector).toMatch(/outline:\s*2px solid var\(--ring\)/)
      expect(block, selector).toMatch(/outline-offset:\s*-2px/)
    }
  })

  it('takes every colour from the palette’s tokens, so both themes and all palettes work', () => {
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(css).not.toMatch(/\b(?:rgb|rgba|hsl|hsla|oklch)\(/)
    expect(css).not.toMatch(/data-theme/)
    expect(rule('.sv-added')).toMatch(/color:\s*var\(--ok\)/)
    expect(rule('.sv-removed')).toMatch(/color:\s*var\(--danger\)/)
    expect(rule('.sv-diff .hljs .hljs-addition')).toMatch(/var\(--ok\)/)
    expect(rule('.sv-diff .hljs .hljs-deletion')).toMatch(/var\(--danger\)/)
  })

  it('sets finished rows back and keeps the ones still going at full contrast', () => {
    expect(rule('.sv-subagent .sv-row__label')).toMatch(/color:\s*var\(--muted-foreground\)/)
    expect(
      rule(".sv-subagent:is([data-status='running'], [data-status='queued']) .sv-row__label"),
    ).toMatch(/color:\s*var\(--foreground\)/)
    expect(
      rule(
        ".sv-subagent:is([data-status='done'], [data-status='failed'], [data-status='cancelled']) .sv-avatar",
      ),
    ).toMatch(/filter:\s*saturate\(0\.7\)/)
  })

  it('cuts a long label with an ellipsis and keeps durations in tabular figures', () => {
    const label = rule('.sv-row__label')
    expect(label).toMatch(/overflow:\s*hidden/)
    expect(label).toMatch(/text-overflow:\s*ellipsis/)
    expect(label).toMatch(/white-space:\s*nowrap/)
    expect(label).toMatch(/min-width:\s*0/)
    expect(rule('.sv-subagent__time')).toMatch(/font-variant-numeric:\s*tabular-nums/)
    expect(rule('.sv-subagent__time')).toMatch(/flex-shrink:\s*0/)
  })

  it('runs an added or removed line’s band from edge to edge, gutters included', () => {
    const band = rule('.sv-diff .hljs :is(.hljs-addition, .hljs-deletion)')
    expect(band).toMatch(/display:\s*inline-block/)
    // Preflight sets border-box: 100 % would stop 24 px short of the right edge.
    expect(band).toMatch(/box-sizing:\s*content-box/)
    expect(band).toMatch(/min-width:\s*100%/)
    expect(band).toMatch(/margin:\s*0 -12px/)
    expect(band).toMatch(/padding:\s*0 12px/)
  })

  it('puts the file list beside the diff from 620 px of tab, measured on the pane', () => {
    expect(css).toMatch(/@container wsp-pane \(width >= 620px\)/)
    expect(css).not.toMatch(/@media[^{]*width/)
  })
})
