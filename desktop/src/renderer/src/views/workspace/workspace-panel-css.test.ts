import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const source = readFileSync('src/renderer/src/views/workspace/workspace-panel.css', 'utf8')
const css = source.replace(/\/\*[\s\S]*?\*\//g, '')

/** The body of the `@container wsp (<condition>)` block. */
function container(condition: string): string {
  const at = css.indexOf(`@container wsp (${condition})`)
  expect(at).toBeGreaterThan(-1)
  const open = css.indexOf('{', at)
  let depth = 0
  for (let i = open; i < css.length; i += 1) {
    if (css[i] === '{') depth += 1
    else if (css[i] === '}' && (depth -= 1) === 0) return css.slice(open + 1, i)
  }
  return ''
}

/** The declarations of the rule for `selector` within `block`. */
function rule(selector: string, block: string): string {
  for (const match of block.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (match[1]!.trim().replace(/\s+/g, ' ') === selector) return match[2]!
  }
  return ''
}

describe('workspace-panel.css: the header in the narrowest panel', () => {
  // Three segments, the scope and two buttons do not fit in 340 px: the id
  // was cut to nothing and the mark sat against the expand button.
  const narrow = container('width < 400px')

  it('takes the agent id out of the picture, and keeps it for assistive technology', () => {
    const id = rule('.wsp-scope__id', narrow)
    expect(id).toMatch(/position:\s*absolute/)
    expect(id).toMatch(/clip-path:\s*inset\(50%\)/)
    // Hidden from the eye only: `display: none` would take it from VoiceOver too.
    expect(id).not.toMatch(/display:\s*none|visibility/)
  })

  it('seats the mark by the tabs, with the room that is left between it and the buttons', () => {
    const scope = rule('.wsp-scope', narrow)
    expect(scope).toMatch(/flex:\s*0 0 auto/)
    expect(scope).toMatch(/margin-right:\s*auto/)
    // The mark itself is never squeezed.
    expect(rule('.wsp-scope__mark', css)).toMatch(/flex-shrink:\s*0/)
  })

  it('closes the segments up without making anything a pointer aims at smaller', () => {
    const segment = rule('.wsp-tabs .mac-segment', narrow)
    // Only the side padding changes: no height, no font size, no hidden label.
    expect(segment.trim()).toBe('padding: 0 7px;')
    expect(narrow).not.toMatch(/font-size|display:\s*none/)
    expect(narrow).not.toMatch(/mac-button|wsp-head__actions/)
  })

  it('still drops the words after the id first, at a wider panel', () => {
    expect(rule('.wsp-scope__what', container('width < 520px'))).toMatch(/display:\s*none/)
  })
})

describe('the chat beside the panel while the gateway is not running', () => {
  // In Chat mode the frame is a row: chat | separator | panel column. The
  // offline block stands in for .chat-desktop there; without a flex basis it
  // shrank to its text, "Waiting for the gateway" sat at the left edge, and the
  // panel was pulled into the middle of the window with the right side empty.
  const chat = readFileSync('src/renderer/src/views/chat/chat.css', 'utf8').replace(
    /\/\*[\s\S]*?\*\//g,
    '',
  )

  it('is a row, so the chat column must claim the width itself', () => {
    expect(rule('.mode-body.wsp-frame', css)).toMatch(/flex-direction:\s*row/)
  })

  it('lets the offline block fill the row the way the connected chat does', () => {
    const offline = rule('.chat-desktop-offline', chat)
    expect(offline).toMatch(/flex:\s*1 1 auto/)
    expect(offline).toMatch(/min-width:\s*0/)
    expect(offline).toMatch(/align-items:\s*center/)
    expect(offline).toMatch(/justify-content:\s*center/)
  })
})
