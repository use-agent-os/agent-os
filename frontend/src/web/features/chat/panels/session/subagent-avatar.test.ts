import { describe, expect, it } from 'vitest'
import {
  AVATAR_COMBINATIONS,
  AVATAR_EYES,
  AVATAR_HEADS,
  AVATAR_HUES,
  AVATAR_MOUTHS,
  AVATAR_TOPS,
  avatarFor,
  avatarId,
  avatarsFor,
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
      ].map((key) => avatarId(avatarFor(key))),
    ).toEqual([
      'teal-round-antenna-dots-o',
      'coral-dome-twin-bars-smile',
      'orange-square-antenna-arcs-flat',
      'blue-round-none-cyclops-o',
    ])
    expect(avatarSvg(avatarFor('agent:main:subagent:e5f6a7b8'))).toMatchInlineSnapshot(
      `"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><rect width="24" height="24" rx="7.2" fill="#d16b65"/><path d="M9 7.8V4.8M15 7.8V4.8" fill="none" stroke="#fff2f0" stroke-width="1.4" stroke-linecap="round"/><path d="M7.75 4.3a1.25 1.25 0 1 0 2.5 0a1.25 1.25 0 1 0 -2.5 0zM13.75 4.3a1.25 1.25 0 1 0 2.5 0a1.25 1.25 0 1 0 -2.5 0z" fill="#fff2f0"/><path d="M5 17.4V14a7 7 0 0 1 14 0v3.4a1.6 1.6 0 0 1-1.6 1.6H6.6A1.6 1.6 0 0 1 5 17.4z" fill="#fff2f0"/><path d="M9.1 9.4h0a0.9 0.9 0 0 1 0.9 0.9v2a0.9 0.9 0 0 1 -0.9 0.9h0a0.9 0.9 0 0 1 -0.9 -0.9v-2a0.9 0.9 0 0 1 0.9 -0.9zM14.9 9.4h0a0.9 0.9 0 0 1 0.9 0.9v2a0.9 0.9 0 0 1 -0.9 0.9h0a0.9 0.9 0 0 1 -0.9 -0.9v-2a0.9 0.9 0 0 1 0.9 -0.9z" fill="#431614"/><path d="M10.2 14.9q1.8 1.8 3.6 0" fill="none" stroke="#431614" stroke-width="1.2" stroke-linecap="round"/></svg>"`,
    )
  })

  it('gives fifty keys many different avatars and uses every trait', () => {
    const specs = KEYS.map(avatarFor)
    expect(new Set(specs.map(avatarId)).size).toBeGreaterThanOrEqual(45)
    expect(new Set(specs.map(visible)).size).toBeGreaterThanOrEqual(25)
    expect(new Set(specs.map((s) => s.hue)).size).toBe(AVATAR_HUES.length)
    expect(new Set(specs.map((s) => s.head)).size).toBe(AVATAR_HEADS.length)
    expect(new Set(specs.map((s) => s.top)).size).toBe(AVATAR_TOPS.length)
    expect(new Set(specs.map((s) => s.eyes)).size).toBe(AVATAR_EYES.length)
    expect(new Set(specs.map((s) => s.mouth)).size).toBe(AVATAR_MOUTHS.length)
  })

  it('has at least two hundred combinations, each drawn differently', () => {
    expect(AVATAR_COMBINATIONS).toBeGreaterThanOrEqual(200)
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

describe('avatarsFor', () => {
  const entries = KEYS.map((seed, order) => ({ seed, order }))

  it('tells apart two children that draw the same colour and head', () => {
    const [first, second] = (() => {
      for (const a of KEYS)
        for (const b of KEYS)
          if (a < b && visible(avatarFor(a)) === visible(avatarFor(b))) return [a, b]
      throw new Error('no collision among the sample keys')
    })()
    const avatars = avatarsFor([
      { seed: first, order: 1 },
      { seed: second, order: 2 },
    ])
    // The earlier one keeps what its key drew; the later one steps its hue only.
    expect(avatars.get(first)).toEqual(avatarFor(first))
    const stepped = avatars.get(second)!
    expect(stepped.hue).toBe((avatarFor(second).hue + 3) % AVATAR_HUES.length)
    expect({ ...stepped, hue: 0 }).toEqual({ ...avatarFor(second), hue: 0 })
  })

  it('leaves no two of the first twenty with the same colour and head', () => {
    const avatars = avatarsFor(entries.slice(0, 20))
    expect(new Set([...avatars.values()].map(visible)).size).toBe(20)
    // Without the rule some of them collide.
    expect(new Set(KEYS.slice(0, 20).map((key) => visible(avatarFor(key)))).size).toBeLessThan(20)
  })

  it('gives a child another colour than the two spawned just before it', () => {
    const avatars = avatarsFor(entries.slice(0, 20))
    const hues = KEYS.slice(0, 20).map((key) => avatars.get(key)!.hue)
    for (const [i, hue] of hues.entries()) {
      expect(hues.slice(Math.max(0, i - 2), i)).not.toContain(hue)
      // Nor the hue next door to the one right before it.
      if (i > 0) expect([1, AVATAR_HUES.length - 1]).not.toContain(Math.abs(hue - hues[i - 1]!))
    }
    // What the keys draw by themselves does repeat a neighbour's colour.
    const own = KEYS.slice(0, 20).map((key) => avatarFor(key).hue)
    expect(own.some((hue, i) => own.slice(Math.max(0, i - 2), i).includes(hue))).toBe(true)
  })

  it('does not depend on the order the list is given in', () => {
    const forward = avatarsFor(entries)
    const shuffled = avatarsFor([...entries].reverse())
    const sorted = avatarsFor([...entries].sort((a, b) => (a.seed < b.seed ? -1 : 1)))
    for (const key of KEYS) {
      expect(shuffled.get(key)).toEqual(forward.get(key))
      expect(sorted.get(key)).toEqual(forward.get(key))
    }
  })

  it('keeps an avatar when later children are added (the next page)', () => {
    const page = avatarsFor(entries.slice(0, 20))
    const all = avatarsFor(entries)
    for (const key of KEYS.slice(0, 20)) expect(all.get(key)).toEqual(page.get(key))
  })

  it('orders ties and missing spawn times by the seed', () => {
    const a = avatarsFor(KEYS.map((seed) => ({ seed })))
    const b = avatarsFor([...KEYS].reverse().map((seed) => ({ seed, order: null })))
    for (const key of KEYS) expect(b.get(key)).toEqual(a.get(key))
  })

  it('changes nothing but the hue, and keeps the seed’s own once a head has used them all', () => {
    const avatars = avatarsFor(entries)
    expect(avatars.size).toBe(KEYS.length)
    for (const key of KEYS) {
      expect({ ...avatars.get(key)!, hue: 0 }).toEqual({ ...avatarFor(key), hue: 0 })
    }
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
})
