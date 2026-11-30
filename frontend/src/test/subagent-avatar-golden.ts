// Golden vectors for the subagent avatar, shared by the web console's and the
// desktop app's tests: the same subagent must show the same avatar in both.
// Each side renders its own row for these children and compares with what is
// written here, so a change to the generator, or to either renderer, is seen
// by both suites.
import { avatarSvg, type AvatarSpec } from '@/lib/subagent-avatar'
import type { SubagentChild } from '@/lib/session-panel/children'

export interface GoldenAvatar {
  /** The child's session key. */
  seed: string
  /** Its `created_at` (ms): the order `avatarsFor` tells neighbours apart by. */
  order: number
  /** What the key draws by itself. */
  solo: string
  /** What it draws as one of these nine, in spawn order. */
  listed: string
}

/** Nine children of one session, in spawn order. Do not regenerate to make a test pass. */
export const AVATAR_GOLDEN: readonly GoldenAvatar[] = [
  {
    seed: 'agent:main:subagent:0a1b2c3d',
    order: 1796000000000,
    solo: 'blue-bucket-bolts-cyclops-none',
    listed: 'blue-bucket-bolts-cyclops-none',
  },
  {
    seed: 'agent:main:subagent:4e5f6a7b',
    order: 1796000001000,
    solo: 'teal-bucket-bolts-bars-flat',
    listed: 'pink-bucket-bolts-bars-flat',
  },
  {
    seed: 'agent:researcher:subagent:8c9d0e1f',
    order: 1796000002000,
    solo: 'violet-bucket-antenna-dots-none',
    listed: 'orange-bucket-antenna-dots-none',
  },
  {
    seed: 'agent:main:subagent:deadbeef',
    order: 1796000003000,
    solo: 'pink-bucket-antenna-visor-none',
    listed: 'green-bucket-antenna-visor-none',
  },
  {
    seed: 'agent:coder:subagent:00c0ffee',
    order: 1796000004000,
    solo: 'orange-dome-twin-arcs-flat',
    listed: 'pink-dome-twin-arcs-flat',
  },
  {
    seed: 'agent:main:subagent:7f3a9b21',
    order: 1796000005000,
    solo: 'pink-round-antenna-visor-o',
    listed: 'amber-round-antenna-visor-o',
  },
  {
    seed: 'agent:main:subagent:b16b00b5',
    order: 1796000006000,
    solo: 'teal-dome-bolts-cyclops-flat',
    listed: 'teal-dome-bolts-cyclops-flat',
  },
  {
    seed: 'agent:main:subagent:5ca1ab1e',
    order: 1796000007000,
    solo: 'teal-bucket-twin-visor-smile',
    listed: 'coral-bucket-twin-visor-smile',
  },
  {
    seed: 'agent:main:subagent:f005ba11',
    order: 1796000008000,
    solo: 'pink-bucket-ears-arcs-flat',
    listed: 'amber-bucket-ears-arcs-flat',
  },
]

/** The first golden child's badged avatar, as the generator's standalone markup. */
export const AVATAR_GOLDEN_MARKUP =
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><rect width="24" height="24" rx="7.2" fill="#4493d8"/><g transform="translate(-1.4 -0.8)"><path d="M3.8 10.4h1a1.3 1.3 0 0 1 1.3 1.3v2a1.3 1.3 0 0 1 -1.3 1.3h-1a1.3 1.3 0 0 1 -1.3 -1.3v-2a1.3 1.3 0 0 1 1.3 -1.3zM19.2 10.4h1a1.3 1.3 0 0 1 1.3 1.3v2a1.3 1.3 0 0 1 -1.3 1.3h-1a1.3 1.3 0 0 1 -1.3 -1.3v-2a1.3 1.3 0 0 1 1.3 -1.3z" fill="#eef6fe"/><path d="M4.4 8.6Q4.3 7 5.9 7h12.2q1.6 0 1.5 1.6l-.9 8.8q-.2 1.6-1.8 1.6H7.1q-1.6 0-1.8-1.6z" fill="#eef6fe"/><path d="M9.3 11.3a2.7 2.7 0 1 0 5.4 0a2.7 2.7 0 1 0 -5.4 0z" fill="#022847"/><path d="M12.05 10.4a0.85 0.85 0 1 0 1.7 0a0.85 0.85 0 1 0 -1.7 0z" fill="#eef6fe"/></g></svg>'

/** The golden children as the rows both tabs render (all finished, so nothing ticks). */
export function goldenChildren(): SubagentChild[] {
  return AVATAR_GOLDEN.map(({ seed, order }, i) => ({
    key: seed,
    agentId: seed.split(':')[1] ?? '',
    agentName: null,
    label: `Golden child ${i + 1}`,
    status: 'done',
    detail: null,
    createdAt: order,
    startedAt: order,
    endedAt: order + 48_000,
    durationMs: 48_000,
  }))
}

/** What an avatar `<svg>` draws, in one comparable string: tile, nudge and every path. */
export function avatarDrawing(svg: Element): string {
  const rect = svg.querySelector('rect')
  const group = svg.querySelector('g')
  return JSON.stringify({
    box: svg.getAttribute('viewBox'),
    tile: [rect?.getAttribute('fill'), rect?.getAttribute('rx')],
    nudge: group?.getAttribute('transform') ?? null,
    paths: [...svg.querySelectorAll('path')].map((path) =>
      ['d', 'fill', 'stroke', 'stroke-width', 'stroke-linecap'].map((name) =>
        path.getAttribute(name),
      ),
    ),
  })
}

/** The same string, from standalone markup. */
export function markupDrawing(markup: string): string {
  return avatarDrawing(new DOMParser().parseFromString(markup, 'image/svg+xml').documentElement)
}

/** The drawing the shared generator gives a badged avatar: what a row must match. */
export function referenceDrawing(spec: AvatarSpec): string {
  return markupDrawing(avatarSvg(spec, { badged: true }))
}
