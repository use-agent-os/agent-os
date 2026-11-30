// Golden vectors for the subagent avatar, shared by the web console's and the
// desktop app's tests: the same subagent must show the same avatar in both.
// Each side renders its own row for these children and compares with what is
// written here, so a change to the generator, or to either renderer, is seen
// by both suites.
import { avatarSvg, type AvatarSpec } from '@/lib/subagent-avatar'
import type { SubagentChild } from '@/lib/session-panel/children'

export interface GoldenAvatar {
  /** The child's session key: the one thing its avatar is drawn from. */
  seed: string
  /** The avatar that key draws (`avatarId`), under `AVATAR_VERSION` 2. */
  id: string
}

/** Nine children of one session. Do not regenerate to make a test pass. */
export const AVATAR_GOLDEN: readonly GoldenAvatar[] = [
  { seed: 'agent:main:subagent:0a1b2c3d', id: 'green-bucket-bolts-cyclops-none' },
  { seed: 'agent:main:subagent:4e5f6a7b', id: 'blue-bucket-bolts-bars-flat' },
  { seed: 'agent:researcher:subagent:8c9d0e1f', id: 'orange-bucket-antenna-dots-none' },
  { seed: 'agent:main:subagent:2f6c81d4', id: 'slate-bucket-antenna-dots-none' },
  { seed: 'agent:coder:subagent:91e3a5c7', id: 'orange-round-none-visor-o' },
  { seed: 'agent:main:subagent:7f3a9b21', id: 'sky-round-antenna-visor-o' },
  { seed: 'agent:main:subagent:c48d02e6', id: 'lime-round-antenna-visor-smile' },
  { seed: 'agent:main:subagent:35b7f9a0', id: 'lime-bucket-antenna-dots-flat' },
  { seed: 'agent:main:subagent:e6a1d473', id: 'green-dome-twin-visor-flat' },
]

/** The first golden child's badged avatar, as the generator's standalone markup. */
export const AVATAR_GOLDEN_MARKUP =
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><rect width="24" height="24" rx="7.2" fill="#059e50"/><g transform="translate(0.3 0.1) scale(0.88)"><path d="M3.8 10.4h1a1.3 1.3 0 0 1 1.3 1.3v2a1.3 1.3 0 0 1 -1.3 1.3h-1a1.3 1.3 0 0 1 -1.3 -1.3v-2a1.3 1.3 0 0 1 1.3 -1.3zM19.2 10.4h1a1.3 1.3 0 0 1 1.3 1.3v2a1.3 1.3 0 0 1 -1.3 1.3h-1a1.3 1.3 0 0 1 -1.3 -1.3v-2a1.3 1.3 0 0 1 1.3 -1.3z" fill="#ecf8ef"/><path d="M4.4 8.6Q4.3 7 5.9 7h12.2q1.6 0 1.5 1.6l-.9 8.8q-.2 1.6-1.8 1.6H7.1q-1.6 0-1.8-1.6z" fill="#ecf8ef"/><path d="M9.3 11.3a2.7 2.7 0 1 0 5.4 0a2.7 2.7 0 1 0 -5.4 0z" fill="#0a2f17"/><path d="M12.05 10.4a0.85 0.85 0 1 0 1.7 0a0.85 0.85 0 1 0 -1.7 0z" fill="#ecf8ef"/></g></svg>'

/** `drawingsDigest` of the nine badged avatars, in the order above. */
export const AVATAR_GOLDEN_DIGEST = 'b26e81d3'

/** When the golden children were spawned (ms); a second apart, in the order above. */
const GOLDEN_SPAWNED = 1796000000000

/** The golden children as the rows both tabs render (all finished, so nothing ticks). */
export function goldenChildren(): SubagentChild[] {
  return AVATAR_GOLDEN.map(({ seed }, i) => {
    const order = GOLDEN_SPAWNED + i * 1000
    return {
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
    }
  })
}

/** What an avatar `<svg>` draws, in one comparable string: tile, transform and every path. */
export function avatarDrawing(svg: Element): string {
  const rect = svg.querySelector('rect')
  const group = svg.querySelector('g')
  return JSON.stringify({
    box: svg.getAttribute('viewBox'),
    tile: [rect?.getAttribute('fill'), rect?.getAttribute('rx')],
    transform: group?.getAttribute('transform') ?? null,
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

/** Several drawings as one short string (FNV-1a), so all nine are pinned without nine literals. */
export function drawingsDigest(drawings: readonly string[]): string {
  let h = 0x811c9dc5
  for (const unit of drawings.join('\n')) {
    h ^= unit.charCodeAt(0)
    h = Math.imul(h, 0x01000193)
  }
  return (h >>> 0).toString(16).padStart(8, '0')
}
