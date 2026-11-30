// A subagent's avatar: a small robot face on a coloured tile, drawn from the
// child's session key alone. The same key gives the same avatar on every load
// and every machine: nothing is fetched and nothing is stored.
//
// Pure and self-contained on purpose (no React, no DOM, no imports), so
// another client can copy this one file and show the same avatar for the same
// subagent. `SubagentAvatar.tsx` is the React renderer; `avatarSvg` is the
// markup for a client without one.

/** Bump when a seed would draw differently (traits, palette, hashing). */
export const AVATAR_VERSION = 1

/** The drawing's square coordinate space; shapes are laid out for a 24 px tile. */
export const AVATAR_BOX = 24
/** The tile's corner radius, in box units (30% of the edge, as the agent tile). */
export const AVATAR_RADIUS = 7.2

export interface AvatarHue {
  name: string
  /** The tile. Mid-tone: it stands out on a light and on a dark surface. */
  bg: string
  /** The head, antennae and ears. */
  face: string
  /** Eyes and mouth, on the head. */
  ink: string
}

/** Ten tiles around the colour wheel, at one lightness and a gentle chroma. */
export const AVATAR_HUES: readonly AvatarHue[] = [
  { name: 'coral', bg: '#d16a69', face: '#fff2f1', ink: '#421616' },
  { name: 'orange', bg: '#cb733e', face: '#fff2ec', ink: '#401a01' },
  { name: 'amber', bg: '#b5840d', face: '#fcf4e6', ink: '#342300' },
  { name: 'green', bg: '#4fa35f', face: '#edf9ee', ink: '#062f11' },
  { name: 'teal', bg: '#0ba493', face: '#e7faf6', ink: '#002e28' },
  { name: 'sky', bg: '#089dc1', face: '#e7f9ff', ink: '#002c38' },
  { name: 'blue', bg: '#558fdb', face: '#eff6ff', ink: '#0c2648' },
  { name: 'indigo', bg: '#8581d9', face: '#f4f4ff', ink: '#232047' },
  { name: 'purple', bg: '#a875c7', face: '#f9f2fe', ink: '#321b3f' },
  { name: 'pink', bg: '#c76a99', face: '#fef1f7', ink: '#3e162b' },
]

export const AVATAR_HEADS = ['square', 'round', 'dome', 'wide', 'bucket'] as const
export const AVATAR_TOPS = ['none', 'antenna', 'twin', 'ears', 'bolts'] as const
export const AVATAR_EYES = ['dots', 'bars', 'arcs', 'rings', 'cyclops', 'visor'] as const
export const AVATAR_MOUTHS = ['none', 'smile', 'flat', 'o'] as const

export type AvatarHead = (typeof AVATAR_HEADS)[number]
export type AvatarTop = (typeof AVATAR_TOPS)[number]
export type AvatarEyes = (typeof AVATAR_EYES)[number]
export type AvatarMouth = (typeof AVATAR_MOUTHS)[number]

/** How many different avatars there are. */
export const AVATAR_COMBINATIONS =
  AVATAR_HUES.length *
  AVATAR_HEADS.length *
  AVATAR_TOPS.length *
  AVATAR_EYES.length *
  AVATAR_MOUTHS.length

export interface AvatarSpec {
  /** Index into `AVATAR_HUES`. */
  hue: number
  head: AvatarHead
  top: AvatarTop
  eyes: AvatarEyes
  mouth: AvatarMouth
}

/** FNV-1a over the seed's UTF-16 units: 32-bit integer maths, the same everywhere. */
function hash(seed: string): number {
  let h = 0x811c9dc5
  for (let i = 0; i < seed.length; i += 1) {
    h ^= seed.charCodeAt(i)
    h = Math.imul(h, 0x01000193)
  }
  return h >>> 0
}

/** Independent draws from one hash (mulberry32), each in `0..n-1`. */
function draws(seed: number): (n: number) => number {
  let a = seed
  return (n) => {
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) % n
  }
}

/** The avatar a seed draws by itself (before a list tells neighbours apart). */
export function avatarFor(seed: string): AvatarSpec {
  const pick = draws(hash(seed))
  const one = <T>(list: readonly T[]): T => list[pick(list.length)] as T
  return {
    hue: pick(AVATAR_HUES.length),
    head: one(AVATAR_HEADS),
    top: one(AVATAR_TOPS),
    eyes: one(AVATAR_EYES),
    mouth: one(AVATAR_MOUTHS),
  }
}

/** An avatar's three colours. */
export function avatarHue(spec: AvatarSpec): AvatarHue {
  return AVATAR_HUES[spec.hue % AVATAR_HUES.length] as AvatarHue
}

/** A short stable name for an avatar: equal ids draw the same picture. */
export function avatarId(spec: AvatarSpec): string {
  return [avatarHue(spec).name, spec.head, spec.top, spec.eyes, spec.mouth].join('-')
}

export interface AvatarEntry {
  seed: string
  /** Spawn order (a creation time or an index); ties fall back to the seed. */
  order?: number | null
}

/** A stride coprime with the palette, so a stepped tile is not the hue next door. */
const HUE_STRIDE = 3

/**
 * The avatars of one list, by seed. Tile colour and head shape are what the
 * eye catches first, so two entries that draw the same pair are told apart:
 * the later one (by spawn order) steps its hue until the pair is free.
 *
 * An entry depends only on the entries spawned before it, so its avatar does
 * not change when others finish, when the list is shown in another order, or
 * when later entries (a next page) are added. When every hue of a head is
 * taken, the entry keeps what its seed drew.
 */
export function avatarsFor(entries: readonly AvatarEntry[]): Map<string, AvatarSpec> {
  const ordered = [...entries].sort(
    (a, b) => (a.order ?? 0) - (b.order ?? 0) || (a.seed < b.seed ? -1 : a.seed > b.seed ? 1 : 0),
  )
  const hues = AVATAR_HUES.length
  const taken = new Set<string>()
  const out = new Map<string, AvatarSpec>()
  for (const { seed } of ordered) {
    if (out.has(seed)) continue
    const spec = avatarFor(seed)
    for (let step = 0; step < hues; step += 1) {
      const hue = (spec.hue + step * HUE_STRIDE) % hues
      if (taken.has(`${hue}:${spec.head}`)) continue
      spec.hue = hue
      break
    }
    taken.add(`${spec.hue}:${spec.head}`)
    out.set(seed, spec)
  }
  return out
}

/* ── Drawing ──────────────────────────────────────────────────────────── */

export interface AvatarShape {
  /** SVG path data in the 24-unit box. */
  d: string
  paint: 'face' | 'ink'
  /** Stroke width for a line (round caps, no fill); a filled shape without it. */
  stroke?: number
}

function n(value: number): string {
  return String(Math.round(value * 100) / 100)
}

/** A rounded rectangle. */
function box(x: number, y: number, w: number, h: number, r: number): string {
  return (
    `M${n(x + r)} ${n(y)}h${n(w - 2 * r)}a${n(r)} ${n(r)} 0 0 1 ${n(r)} ${n(r)}` +
    `v${n(h - 2 * r)}a${n(r)} ${n(r)} 0 0 1 ${n(-r)} ${n(r)}` +
    `h${n(2 * r - w)}a${n(r)} ${n(r)} 0 0 1 ${n(-r)} ${n(-r)}` +
    `v${n(2 * r - h)}a${n(r)} ${n(r)} 0 0 1 ${n(r)} ${n(-r)}z`
  )
}

function disc(cx: number, cy: number, r: number): string {
  return `M${n(cx - r)} ${n(cy)}a${n(r)} ${n(r)} 0 1 0 ${n(2 * r)} 0a${n(r)} ${n(r)} 0 1 0 ${n(-2 * r)} 0z`
}

interface HeadGeometry {
  d: string
  /** Where things attach: the top edge and the two sides. */
  top: number
  left: number
  right: number
}

const HEAD: Record<AvatarHead, HeadGeometry> = {
  square: { d: box(5, 7, 14, 12, 3.4), top: 7, left: 5, right: 19 },
  round: { d: box(5, 6.6, 14, 12.8, 6.4), top: 6.6, left: 5, right: 19 },
  dome: {
    d: 'M5 17.4V14a7 7 0 0 1 14 0v3.4a1.6 1.6 0 0 1-1.6 1.6H6.6A1.6 1.6 0 0 1 5 17.4z',
    top: 7,
    left: 5,
    right: 19,
  },
  wide: { d: box(3.4, 8, 17.2, 10.6, 5.3), top: 8, left: 3.4, right: 20.6 },
  bucket: {
    d: 'M4.4 8.6Q4.3 7 5.9 7h12.2q1.6 0 1.5 1.6l-.9 8.8q-.2 1.6-1.8 1.6H7.1q-1.6 0-1.8-1.6z',
    top: 7,
    left: 4.8,
    right: 19.2,
  },
}

/** The face sits high on the head: a status badge may cover the tile's lower right corner. */
const EYE_Y = 11.3
const EYE_X = [9.1, 14.9] as const
const MOUTH_Y = 14.9

function topShapes(top: AvatarTop, head: HeadGeometry): AvatarShape[] {
  const y = head.top
  switch (top) {
    case 'antenna':
      return [
        { d: `M12 ${n(y + 0.5)}V${n(y - 2.6)}`, paint: 'face', stroke: 1.5 },
        { d: disc(12, y - 3.2, 1.6), paint: 'face' },
      ]
    case 'twin':
      return [
        {
          d: `M9 ${n(y + 0.8)}V${n(y - 2.2)}M15 ${n(y + 0.8)}V${n(y - 2.2)}`,
          paint: 'face',
          stroke: 1.4,
        },
        { d: disc(9, y - 2.7, 1.25) + disc(15, y - 2.7, 1.25), paint: 'face' },
      ]
    case 'ears': {
      const l = head.left + 0.6
      const r = head.right - 0.6
      return [
        {
          d:
            `M${n(l)} ${n(y + 4)}L${n(l + 0.4)} ${n(y - 3.4)}L${n(l + 5)} ${n(y + 1)}z` +
            `M${n(r)} ${n(y + 4)}L${n(r - 0.4)} ${n(y - 3.4)}L${n(r - 5)} ${n(y + 1)}z`,
          paint: 'face',
        },
      ]
    }
    case 'bolts':
      return [
        {
          d: box(head.left - 2.3, 10.4, 3.6, 4.6, 1.3) + box(head.right - 1.3, 10.4, 3.6, 4.6, 1.3),
          paint: 'face',
        },
      ]
    default:
      return []
  }
}

function eyeShapes(eyes: AvatarEyes): AvatarShape[] {
  const [l, r] = EYE_X
  switch (eyes) {
    case 'bars':
      return [
        {
          d: box(l - 0.9, EYE_Y - 1.9, 1.8, 3.8, 0.9) + box(r - 0.9, EYE_Y - 1.9, 1.8, 3.8, 0.9),
          paint: 'ink',
        },
      ]
    case 'arcs':
      return [
        {
          d: `M${n(l - 1.6)} ${n(EYE_Y + 0.7)}q1.6-2.2 3.2 0M${n(r - 1.6)} ${n(EYE_Y + 0.7)}q1.6-2.2 3.2 0`,
          paint: 'ink',
          stroke: 1.3,
        },
      ]
    case 'rings':
      return [{ d: disc(l, EYE_Y, 1.55) + disc(r, EYE_Y, 1.55), paint: 'ink', stroke: 1.1 }]
    case 'cyclops':
      return [
        { d: disc(12, EYE_Y, 2.7), paint: 'ink' },
        { d: disc(12.9, EYE_Y - 0.9, 0.85), paint: 'face' },
      ]
    case 'visor':
      return [
        { d: box(6.4, EYE_Y - 2, 11.2, 4, 2), paint: 'ink' },
        { d: disc(l + 0.4, EYE_Y, 0.85) + disc(r - 0.4, EYE_Y, 0.85), paint: 'face' },
      ]
    default:
      return [{ d: disc(l, EYE_Y, 1.4) + disc(r, EYE_Y, 1.4), paint: 'ink' }]
  }
}

function mouthShapes(mouth: AvatarMouth): AvatarShape[] {
  switch (mouth) {
    case 'smile':
      return [{ d: `M10.2 ${n(MOUTH_Y)}q1.8 1.8 3.6 0`, paint: 'ink', stroke: 1.2 }]
    case 'flat':
      return [{ d: `M10.4 ${n(MOUTH_Y + 0.5)}h3.2`, paint: 'ink', stroke: 1.2 }]
    case 'o':
      return [{ d: disc(12, MOUTH_Y + 0.5, 1.15), paint: 'ink' }]
    default:
      return []
  }
}

/** What to draw on the tile, back to front. */
export function avatarShapes(spec: AvatarSpec): AvatarShape[] {
  const head = HEAD[spec.head]
  return [
    ...topShapes(spec.top, head),
    { d: head.d, paint: 'face' },
    ...eyeShapes(spec.eyes),
    ...mouthShapes(spec.mouth),
  ]
}

/** The avatar as standalone SVG markup, for a client without the React renderer. */
export function avatarSvg(spec: AvatarSpec, size: number = AVATAR_BOX): string {
  const hue = avatarHue(spec)
  const paths = avatarShapes(spec)
    .map((shape) =>
      shape.stroke
        ? `<path d="${shape.d}" fill="none" stroke="${hue[shape.paint]}" stroke-width="${shape.stroke}" stroke-linecap="round"/>`
        : `<path d="${shape.d}" fill="${hue[shape.paint]}"/>`,
    )
    .join('')
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${AVATAR_BOX} ${AVATAR_BOX}" ` +
    `width="${size}" height="${size}" aria-hidden="true">` +
    `<rect width="${AVATAR_BOX}" height="${AVATAR_BOX}" rx="${AVATAR_RADIUS}" fill="${hue.bg}"/>` +
    `${paths}</svg>`
  )
}
