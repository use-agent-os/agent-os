// The numbers of motion live in one place and are those of the stylesheets.
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import * as presets from './presets'

const { EASE, TIME } = presets
const css = readFileSync('src/web/styles/tokens.css', 'utf8')
const kebab = (name: string) => name.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)

/** Every duration, in seconds, in a variant or a transition. */
function durations(value: unknown): number[] {
  if (!value || typeof value !== 'object') return []
  return Object.entries(value).flatMap(([key, v]) =>
    key === 'duration' && typeof v === 'number' ? [v] : durations(v),
  )
}

describe('motion presets', () => {
  it('take their durations and curves from tokens.css', () => {
    for (const [name, seconds] of Object.entries(TIME)) {
      expect(css, name).toMatch(new RegExp(`--duration-${name}: ${Math.round(seconds * 1000)}ms;`))
    }
    for (const [name, points] of Object.entries(EASE)) {
      expect(css, name).toContain(`--ease-${kebab(name)}: cubic-bezier(${points.join(', ')});`)
    }
  })

  it('use only those, on curves that never overshoot', () => {
    const all = Object.values(presets).flatMap(durations)
    expect(all.length).toBeGreaterThan(8)
    for (const seconds of all) expect(Object.values(TIME)).toContain(seconds)
    expect(JSON.stringify(presets)).not.toMatch(/spring|bounce|stiffness/)
    for (const [, y1, , y2] of Object.values(EASE)) {
      for (const y of [y1, y2]) expect(y).toBeLessThanOrEqual(1)
      for (const y of [y1, y2]) expect(y).toBeGreaterThanOrEqual(0)
    }
  })

  it('never make what leaves slower than what comes', () => {
    const { here, away } = presets.box
    const exit = Math.max(...durations(away({ current: null })))
    expect(exit).toBeGreaterThan(0)
    expect(exit).toBeLessThanOrEqual(Math.max(...durations(here)))
  })
})
