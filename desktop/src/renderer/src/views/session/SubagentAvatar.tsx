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
  /** Edge of the tile in px. */
  size?: number
}

/**
 * A subagent's own face, drawn by the generator the web console uses
 * (`@/lib/subagent-avatar`): the same child has the same face in both.
 * Decorative: the row's name says who it is.
 */
export function SubagentAvatar({
  seed,
  avatar = avatarFor(seed),
  badged = false,
  size = AVATAR_BOX,
}: SubagentAvatarProps) {
  const hue = avatarHue(avatar)
  return (
    <svg
      aria-hidden="true"
      className="sv-avatar"
      data-avatar={avatarId(avatar)}
      viewBox={`0 0 ${AVATAR_BOX} ${AVATAR_BOX}`}
      width={size}
      height={size}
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
