import { useQueryClient, type InfiniteData } from '@tanstack/react-query'
import { useCallback, useMemo, useSyncExternalStore } from 'react'
import { cachedChildAvatars, childrenQueryKey } from '@/lib/session-panel/child-avatars'
import type { ChildrenPageWire } from '@/lib/session-panel/children'
import {
  AVATAR_BADGE_NUDGE,
  AVATAR_BOX,
  AVATAR_RADIUS,
  avatarFor,
  avatarHue,
  avatarId,
  avatarShapes,
  type AvatarSpec,
} from '@/lib/subagent-avatar'

export interface SubagentAvatarProps {
  /** The child's session key: what the avatar is drawn from. */
  seed: string
  /** The avatar the child has within its list, when a list told neighbours apart. */
  avatar?: AvatarSpec
  /** A status badge sits on the lower right corner: the character moves clear of it. */
  badged?: boolean
  /** Edge of the tile in px (default 24, the agent tile's size). */
  size?: number
  className?: string
}

/**
 * A subagent's own face: `subagent-avatar.ts` drawn as inline SVG. Decorative,
 * like the agent tile: the name is in the text next to it.
 */
export function SubagentAvatar({
  seed,
  avatar = avatarFor(seed),
  badged = false,
  size = AVATAR_BOX,
  className,
}: SubagentAvatarProps) {
  const hue = avatarHue(avatar)
  return (
    <svg
      aria-hidden
      data-slot="subagent-avatar"
      data-avatar={avatarId(avatar)}
      viewBox={`0 0 ${AVATAR_BOX} ${AVATAR_BOX}`}
      width={size}
      height={size}
      className={className}
    >
      <rect width={AVATAR_BOX} height={AVATAR_BOX} rx={AVATAR_RADIUS} fill={hue.bg} />
      <g
        transform={
          badged ? `translate(${AVATAR_BADGE_NUDGE.x} ${AVATAR_BADGE_NUDGE.y})` : undefined
        }
      >
        {avatarShapes(avatar).map((shape) =>
          shape.stroke ? (
            <path
              key={shape.d}
              d={shape.d}
              fill="none"
              stroke={hue[shape.paint]}
              strokeWidth={shape.stroke}
              strokeLinecap="round"
            />
          ) : (
            <path key={shape.d} d={shape.d} fill={hue[shape.paint]} />
          ),
        )}
      </g>
    </svg>
  )
}

/**
 * A child's avatar outside its list (the transcript's subagent card): the one
 * its row has when the Session tab has listed `parent`'s children, else what
 * its key draws by itself. It only reads what is cached; it never asks.
 */
export function ListedSubagentAvatar({
  parent,
  ...props
}: Omit<SubagentAvatarProps, 'avatar'> & { parent: string }) {
  const queryClient = useQueryClient()
  const subscribe = useCallback(
    (onChange: () => void) => queryClient.getQueryCache().subscribe(onChange),
    [queryClient],
  )
  const data = useSyncExternalStore(subscribe, () =>
    queryClient.getQueryData<InfiniteData<ChildrenPageWire>>(childrenQueryKey(parent)),
  )
  const avatar = useMemo(() => cachedChildAvatars(data)?.get(props.seed), [data, props.seed])
  return <SubagentAvatar {...props} avatar={avatar} />
}
