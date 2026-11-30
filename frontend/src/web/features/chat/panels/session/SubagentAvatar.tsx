import { memo } from 'react'
import {
  AVATAR_BADGE_TRANSFORM,
  AVATAR_BOX,
  AVATAR_RADIUS,
  avatarFor,
  avatarHue,
  avatarId,
  avatarShapes,
} from '@/lib/subagent-avatar'

export interface SubagentAvatarProps {
  /** The child's session key: the one thing the avatar is drawn from. */
  seed: string
  /** A status badge sits on the lower right corner: the character keeps clear of it. */
  badged?: boolean
  /** Edge of the tile in px (default 24, the agent tile's size). */
  size?: number
  className?: string
}

/**
 * A subagent's own face: `subagent-avatar.ts` drawn as inline SVG. Decorative,
 * like the agent tile: the name is in the text next to it. Memoised: a row
 * re-renders every second while a sibling runs, its avatar does not.
 */
export const SubagentAvatar = memo(function SubagentAvatar({
  seed,
  badged = false,
  size = AVATAR_BOX,
  className,
}: SubagentAvatarProps) {
  const avatar = avatarFor(seed)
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
      <g transform={badged ? AVATAR_BADGE_TRANSFORM : undefined}>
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
})
