import {
  AVATAR_BOX,
  AVATAR_RADIUS,
  avatarHue,
  avatarId,
  avatarShapes,
  type AvatarSpec,
} from './subagent-avatar'

export interface SubagentAvatarProps {
  avatar: AvatarSpec
  /** Edge of the tile in px (default 24, the agent tile's size). */
  size?: number
  className?: string
}

/**
 * A subagent's own face: `subagent-avatar.ts` drawn as inline SVG. Decorative,
 * like the agent tile: the name is in the text next to it.
 */
export function SubagentAvatar({ avatar, size = AVATAR_BOX, className }: SubagentAvatarProps) {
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
    </svg>
  )
}
