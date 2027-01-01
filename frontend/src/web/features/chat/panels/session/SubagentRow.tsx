import { Ban, Check, Clock3, X } from 'lucide-react'
import { Link } from 'react-router'
import { t } from '@/i18n'
import '@/i18n/en/webSession'
import { sessionKeyToPath } from '@/web/shell/session-url'
import {
  childDurationMs,
  type StatusNote,
  type StatusPhase,
  type SubagentChild,
  type SubagentStatus,
} from '@/lib/session-panel/children'
import { formatDuration } from '@/lib/session-panel/duration'
import { SubagentAvatar } from './SubagentAvatar'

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
  blocked: () => t('webSession.sessionStatusBlocked'),
}

const PHASE_LABEL: Record<StatusPhase, () => string> = {
  working: () => t('webSession.sessionNotePhaseWorking'),
  blocked: () => t('webSession.sessionNotePhaseBlocked'),
  in_review: () => t('webSession.sessionNotePhaseInReview'),
  done: () => t('webSession.sessionNotePhaseDone'),
}

/** A child's own progress note in words ("Blocked: waiting for the API key"). Plain text. */
export function noteLabel(note: StatusNote): string {
  const phase = PHASE_LABEL[note.phase]()
  return note.note ? t('webSession.sessionSubagentNote', { phase, note: note.note }) : phase
}

/** A child's state in words: the folded state, or the task's own when it says more. */
export function statusLabel(child: Pick<SubagentChild, 'status' | 'detail'>): string {
  const detail = child.status === 'failed' && child.detail ? DETAIL_LABEL[child.detail] : undefined
  return (detail ?? STATUS_LABEL[child.status])()
}

const ICONS = { queued: Clock3, running: null, done: Check, failed: X, cancelled: Ban }

function BadgeIcon({ status }: { status: SubagentStatus }) {
  const Icon = ICONS[status]
  return Icon ? <Icon key={status} className="anim-fade-in" /> : null
}

/**
 * One subagent: its own avatar with a status badge, its label (cut with an
 * ellipsis, whole in the tooltip) and how long it ran. A link to the child's
 * session, so a modified click opens it in a new tab.
 */
export function SubagentRow({ child, now }: { child: SubagentChild; now: number }) {
  const status = statusLabel(child)
  const elapsed = childDurationMs(child, now)
  const duration = elapsed === null ? null : formatDuration(elapsed)
  const agent = child.agentName ?? child.agentId
  // The avatar is decorative; the agent's name rides on the row's own name.
  const named = child.agentName ? `${child.label} (${child.agentName})` : child.label
  // A child that was refused tool calls still ends "done": say so beside its state.
  const refused = child.refused ?? []
  const refusedNote = refused.length
    ? t('webSession.sessionSubagentRefused', { count: refused.length })
    : null
  const attempt = child.attempt
    ? t('webSession.sessionSubagentAttempt', { attempt: child.attempt })
    : null
  const said = [status, attempt, refusedNote].filter(Boolean).join(', ')
  // The child's own words (`set_status`): shown as text, never as markup.
  const note = child.statusNote ? noteLabel(child.statusNote) : null
  const name =
    duration === null
      ? t('webSession.sessionSubagentRowQueued', { label: named, status: said })
      : t('webSession.sessionSubagentRow', { label: named, status: said, duration })
  const refusedLines = refused.map((r) => (r.reason ? `${r.tool}: ${r.reason}` : r.tool))
  return (
    <Link
      to={sessionKeyToPath(child.key)}
      aria-label={name}
      title={[
        `${child.label}`,
        `${said}${agent ? ` · ${agent}` : ''}`,
        ...(note ? [note] : []),
        ...refusedLines,
      ].join('\n')}
      data-status={child.status}
      data-refused={refused.length ? 'true' : undefined}
      className="ws-subagent target"
    >
      <span className="ws-subagent-avatar" aria-hidden>
        <SubagentAvatar seed={child.key} badged />
        <span className="ws-subagent-badge motion-status" data-status={child.status}>
          {child.status === 'running' ? (
            <span className="ws-subagent-core" />
          ) : (
            <BadgeIcon status={child.status} />
          )}
        </span>
      </span>
      <span className="ws-subagent-text">
        <span className="ws-subagent-label">{child.label}</span>
        {note ? (
          <span className="ws-subagent-note" data-phase={child.statusNote?.phase}>
            {note}
          </span>
        ) : null}
      </span>
      <span className="ws-subagent-time" data-status={child.status} aria-hidden>
        {refusedNote ? `${duration ?? status} · ${refusedNote}` : (duration ?? status)}
      </span>
    </Link>
  )
}
