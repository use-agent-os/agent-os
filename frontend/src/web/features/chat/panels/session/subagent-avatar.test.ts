import { describe, expect, it } from 'vitest'
import * as avatarModule from './subagent-avatar'
import {
  AVATAR_BADGE_TRANSFORM,
  AVATAR_COMBINATIONS,
  AVATAR_EYES,
  AVATAR_HEADS,
  AVATAR_HUES,
  AVATAR_MOUTHS,
  AVATAR_TOPS,
  avatarFor,
  avatarId,
  avatarShapes,
  avatarSvg,
  type AvatarSpec,
} from './subagent-avatar'

/** Fifty child keys of the gateway's shape, fixed. */
const KEYS = Array.from({ length: 50 }, (_, i) => {
  const id = (((i + 1) * 2654435761) >>> 0).toString(16).padStart(8, '0')
  return `agent:${i % 3 ? 'main' : 'researcher'}:subagent:${id}`
})

function visible(spec: AvatarSpec): string {
  return `${spec.hue}:${spec.head}`
}

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5]
    .map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)) as [
    number,
    number,
    number,
  ]
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** WCAG contrast ratio of two colours. */
function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number]
  return (hi + 0.05) / (lo + 0.05)
}

describe('avatarFor', () => {
  it('draws the same avatar for the same seed, every time', () => {
    for (const key of KEYS) {
      expect(avatarFor(key)).toEqual(avatarFor(key))
      expect(avatarSvg(avatarFor(key))).toBe(avatarSvg(avatarFor(key)))
    }
  })

  it('is pinned for known keys, so a change to the hashing or the traits is seen', () => {
    expect(
      [
        'agent:researcher:subagent:a1b2c3d4',
        'agent:main:subagent:e5f6a7b8',
        'agent:main:subagent:c9d0e1f2',
        'agent:main:subagent:11aa22bb',
        'agent:writer:subagent:0f1e2d3c',
        '',
      ].map((key) => avatarId(avatarFor(key))),
    ).toEqual([
      'blue-round-antenna-dots-o',
      'lime-dome-twin-bars-smile',
      'violet-square-antenna-arcs-flat',
      'coral-round-none-cyclops-o',
      'slate-bucket-ears-visor-o',
      'rose-wide-antenna-arcs-o',
    ])
    expect(avatarModule.AVATAR_VERSION).toBe(2)
    expect(avatarSvg(avatarFor('agent:main:subagent:e5f6a7b8'))).toMatchInlineSnapshot(
      `"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><rect width="24" height="24" rx="7.2" fill="#7f9d06"/><path d="M9 7.8V4.8M15 7.8V4.8" fill="none" stroke="#f2f7e9" stroke-width="1.4" stroke-linecap="round"/><path d="M7.75 4.3a1.25 1.25 0 1 0 2.5 0a1.25 1.25 0 1 0 -2.5 0zM13.75 4.3a1.25 1.25 0 1 0 2.5 0a1.25 1.25 0 1 0 -2.5 0z" fill="#f2f7e9"/><path d="M5 17.4V14a7 7 0 0 1 14 0v3.4a1.6 1.6 0 0 1-1.6 1.6H6.6A1.6 1.6 0 0 1 5 17.4z" fill="#f2f7e9"/><path d="M9.1 9.4h0a0.9 0.9 0 0 1 0.9 0.9v2a0.9 0.9 0 0 1 -0.9 0.9h0a0.9 0.9 0 0 1 -0.9 -0.9v-2a0.9 0.9 0 0 1 0.9 -0.9zM14.9 9.4h0a0.9 0.9 0 0 1 0.9 0.9v2a0.9 0.9 0 0 1 -0.9 0.9h0a0.9 0.9 0 0 1 -0.9 -0.9v-2a0.9 0.9 0 0 1 0.9 -0.9z" fill="#222b04"/><path d="M10.2 14.9q1.8 1.8 3.6 0" fill="none" stroke="#222b04" stroke-width="1.2" stroke-linecap="round"/></svg>"`,
    )
  })

  it('gives fifty keys many different avatars and uses every trait', () => {
    const specs = KEYS.map(avatarFor)
    expect(new Set(specs.map(avatarId)).size).toBeGreaterThanOrEqual(45)
    // What the eye catches first, the tile colour with the head's shape.
    expect(new Set(specs.map(visible)).size).toBeGreaterThanOrEqual(30)
    expect(new Set(specs.map((s) => s.hue)).size).toBe(AVATAR_HUES.length)
    expect(new Set(specs.map((s) => s.head)).size).toBe(AVATAR_HEADS.length)
    expect(new Set(specs.map((s) => s.top)).size).toBe(AVATAR_TOPS.length)
    expect(new Set(specs.map((s) => s.eyes)).size).toBe(AVATAR_EYES.length)
    expect(new Set(specs.map((s) => s.mouth)).size).toBe(AVATAR_MOUTHS.length)
  })

  it('has twelve tiles and 7,200 combinations, each drawn differently', () => {
    expect(AVATAR_HUES).toHaveLength(12)
    expect(new Set(AVATAR_HUES.map((hue) => hue.bg)).size).toBe(12)
    expect(new Set(AVATAR_HUES.map((hue) => hue.name)).size).toBe(12)
    expect(AVATAR_COMBINATIONS).toBe(7200)
    const drawings = new Set<string>()
    for (let hue = 0; hue < AVATAR_HUES.length; hue += 1)
      for (const head of AVATAR_HEADS)
        for (const top of AVATAR_TOPS)
          for (const eyes of AVATAR_EYES)
            for (const mouth of AVATAR_MOUTHS)
              drawings.add(avatarSvg({ hue, head, top, eyes, mouth }))
    expect(drawings.size).toBe(AVATAR_COMBINATIONS)
  })

  it('takes an empty seed and one outside ASCII', () => {
    expect(AVATAR_HEADS).toContain(avatarFor('').head)
    expect(avatarFor('agent:main:subagent:日本')).toEqual(avatarFor('agent:main:subagent:日本'))
  })
})

describe('one rule: the seed alone', () => {
  it('has no way to take a list, an order or a neighbour into account', () => {
    expect(avatarFor).toHaveLength(1)
    expect(
      Object.keys(avatarModule).filter((name) => /avatarsFor|order|neighbou?r/i.test(name)),
    ).toEqual([])
  })

  it('draws a key the same whatever was drawn before it, in whatever order', () => {
    const alone = new Map(KEYS.map((key) => [key, avatarSvg(avatarFor(key), { badged: true })]))
    const orders = [
      [...KEYS].reverse(),
      [...KEYS].sort(),
      // An earlier sibling gone, a page of twenty, a later page first.
      KEYS.slice(1),
      KEYS.slice(0, 20),
      [...KEYS.slice(20), ...KEYS.slice(0, 20)],
    ]
    for (const order of orders)
      for (const key of order)
        expect(avatarSvg(avatarFor(key), { badged: true })).toBe(alone.get(key))
  })
})

describe('drawing', () => {
  it('stays inside the tile', () => {
    for (const head of AVATAR_HEADS)
      for (const top of AVATAR_TOPS) {
        const shapes = avatarShapes({ hue: 0, head, top, eyes: 'visor', mouth: 'smile' })
        for (const shape of shapes) {
          // Absolute coordinates only (after M, L, V, H): relative ones are small offsets.
          for (const [, x, y] of shape.d.matchAll(/[ML](-?[\d.]+) (-?[\d.]+)/g)) {
            expect(Number(x)).toBeGreaterThanOrEqual(0.5)
            expect(Number(x)).toBeLessThanOrEqual(23.5)
            expect(Number(y)).toBeGreaterThanOrEqual(0.5)
            expect(Number(y)).toBeLessThanOrEqual(23.5)
          }
        }
      }
  })

  it('reads on a light and on a dark surface', () => {
    // tokens.css: --surface-0/1 of the dark and of the light theme.
    const dark = ['#0b0c0e', '#111316']
    const light = ['#f5f5f0', '#ffffff']
    for (const hue of AVATAR_HUES) {
      for (const surface of dark) expect(contrast(hue.bg, surface)).toBeGreaterThanOrEqual(4.5)
      for (const surface of light) expect(contrast(hue.bg, surface)).toBeGreaterThanOrEqual(2.8)
      expect(contrast(hue.face, hue.bg)).toBeGreaterThanOrEqual(2.8)
      expect(contrast(hue.ink, hue.face)).toBeGreaterThanOrEqual(7)
    }
  })

  it('needs nothing from the network: plain markup with inline colours', () => {
    const svg = avatarSvg(avatarFor(KEYS[0]!), { badged: true })
    expect(svg.startsWith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"')).toBe(true)
    expect(svg).toContain('aria-hidden="true"')
    expect(svg).not.toMatch(/href|url\(|<image|<use/)
  })

  it('keeps the whole face clear of a status badge', () => {
    // session-panel.css: a 13 px badge with a 2 px ring, 4 px and 3 px outside the 24 px tile.
    const badge = { cx: 24 + 4 - 6.5, cy: 24 + 3 - 6.5, r: 6.5 + 2 }
    const [, tx, ty, scale] = AVATAR_BADGE_TRANSFORM.match(
      /^translate\(([\d.-]+) ([\d.-]+)\) scale\(([\d.]+)\)$/,
    )!.map(Number) as [number, number, number, number]
    // The corners of the box the eyes and the mouth are drawn in (the widest: a visor, a smile).
    const face = [
      [17.6, 9.3],
      [17.6, 13.3],
      [13.8, 16.2],
    ]
    for (const [x, y] of face) {
      const d = Math.hypot(x! * scale + tx - badge.cx, y! * scale + ty - badge.cy)
      expect(d).toBeGreaterThan(badge.r + 0.5)
    }
    expect(avatarSvg(avatarFor(KEYS[0]!), { badged: true })).toContain(
      `<g transform="${AVATAR_BADGE_TRANSFORM}">`,
    )
    expect(avatarSvg(avatarFor(KEYS[0]!))).not.toContain('transform')
  })
})
