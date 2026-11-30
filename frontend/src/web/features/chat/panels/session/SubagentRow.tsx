import { Ban, Check, Clock3, X } from 'lucide-react'
import { Link } from 'react-router'
import { t } from '@/i18n'
import '@/i18n/en/webSession'
import { sessionKeyToPath } from '@/web/shell/session-url'
import {
  childDurationMs,
  type SubagentChild,
  type SubagentStatus,
} from '@/lib/session-panel/children'
import { formatDuration } from '@/lib/session-panel/duration'
import { SubagentAvatar } from './SubagentAvatar'
import type { AvatarSpec } from '@/lib/subagent-avatar'

/** A literal key per state: the catalog check follows lookup tables, not templates. */
const STATUS_LABEL: Record<SubagentStatus, () => string> = {
  queued: () => t('webSession.sessionStatusQueued'),
  running: () => t('webSession.sessionStatusRunning'),
  done: () => t('webSession.sessionStatusDone'),
  failed: () => t('webSession.sessionStatusFailed'),
  cancelled: () => t('webSession.sessionStatusCancelled'),
}

const DETAIL_LABEL: Record<string, () => string> = {
  timeout: () => t('webSession.sessionStatusTimeout'),
  abandoned: () => t('webSession.sessionStatusAbandoned'),
  interrupted: () => t('webSession.sessionStatusInterrupted'),
}

/** A child's state in words: the folded state, or the task's own when it says more. */
export function statusLabel(child: Pick<SubagentChild, 'status' | 'detail'>): string {
  const detail = child.status === 'failed' && child.detail ? DETAIL_LABEL[child.detail] : undefined
  return (detail ?? STATUS_LABEL[child.status])()
}

function BadgeIcon({ status }: { status: SubagentStatus }) {
  if (status === 'queued') return <Clock3 />
  if (status === 'done') return <Check />
  if (status === 'failed') return <X />
  if (status === 'cancelled') return <Ban />
  return null
}

/**
 * One subagent: its own avatar with a status badge, its label (cut with an
 * ellipsis, whole in the tooltip) and how long it ran. A link to the child's
 * session, so a modified click opens it in a new tab.
 */
export function SubagentRow({
  child,
  now,
  avatar,
}: {
  child: SubagentChild
  now: number
  /** The child's avatar within its list; what its key draws by itself when not given. */
  avatar?: AvatarSpec
}) {
  const status = statusLabel(child)
  const elapsed = childDurationMs(child, now)
  const duration = elapsed === null ? null : formatDuration(elapsed)
  const agent = child.agentName ?? child.agentId
  // The avatar is decorative; the agent's name rides on the row's own name.
  const named = child.agentName ? `${child.label} (${child.agentName})` : child.label
  const name =
    duration === null
      ? t('webSession.sessionSubagentRowQueued', { label: named, status })
      : t('webSession.sessionSubagentRow', { label: named, status, duration })
  return (
    <Link
      to={sessionKeyToPath(child.key)}
      aria-label={name}
      title={`${child.label}\n${status}${agent ? ` · ${agent}` : ''}`}
      data-status={child.status}
      className="ws-subagent target"
    >
      <span className="ws-subagent-avatar" aria-hidden>
        <SubagentAvatar seed={child.key} avatar={avatar} badged />
        <span className="ws-subagent-badge motion-status" data-status={child.status}>
          {child.status === 'running' ? (
            <span className="ws-subagent-core" />
          ) : (
            <BadgeIcon status={child.status} />
          )}
        </span>
      </span>
      <span className="ws-subagent-label">{child.label}</span>
      <span className="ws-subagent-time" data-status={child.status} aria-hidden>
        {duration ?? status}
      </span>
    </Link>
  )
}
