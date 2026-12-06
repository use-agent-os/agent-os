import { Ban, Check, Clock3, X } from 'lucide-react'
import { Link } from 'react-router'
import { childDurationMs, type SubagentChild } from '@/lib/session-panel/children'
import { formatDuration } from '@/lib/session-panel/duration'
import { sessionPath } from '~/components/sidebar/SessionRow'
import { noteLabel, rowName, statusLabel } from './logic'
import { SubagentAvatar } from './SubagentAvatar'

const BADGE_ICON = { queued: Clock3, done: Check, failed: X, cancelled: Ban } as const

/**
 * One subagent: its own avatar with a status badge, its label (cut with an
 * ellipsis, whole in the tooltip) and how long it ran. A link to the child's
 * conversation, pushed so Back returns to this one, as the transcript's
 * "Open session" does. The avatar and badge are decorative: the link's name
 * carries the label, the status and the duration.
 */
export function SubagentRow({ child, now }: { child: SubagentChild; now: number }) {
  const status = statusLabel(child)
  const elapsed = childDurationMs(child, now)
  const duration = elapsed === null ? null : formatDuration(elapsed)
  const agent = child.agentName ?? child.agentId
  const Icon = child.status === 'running' ? null : BADGE_ICON[child.status]
  // The child's own words (`set_status`): shown as text, never as markup.
  const note = child.statusNote ? noteLabel(child.statusNote) : null
  return (
    <Link
      to={sessionPath(child.key)}
      className="sv-row sv-subagent"
      data-status={child.status}
      aria-label={rowName(child, status, duration)}
      title={`${child.label}\n${status}${agent ? ` · ${agent}` : ''}${note ? `\n${note}` : ''}`}
      draggable={false}
    >
      <span className="sv-subagent__avatar" aria-hidden="true">
        <SubagentAvatar seed={child.key} badged />
        <span className="sv-badge" data-status={child.status}>
          {Icon ? (
            <Icon size={9} strokeWidth={3.5} aria-hidden />
          ) : (
            <span className="sv-badge__core" />
          )}
        </span>
      </span>
      <span className="sv-subagent__text">
        <span className="sv-row__label">{child.label}</span>
        {note ? (
          <span className="sv-subagent__note" data-phase={child.statusNote?.phase}>
            {note}
          </span>
        ) : null}
      </span>
      <span className="sv-subagent__time" aria-hidden="true">
        {duration ?? status}
      </span>
    </Link>
  )
}
