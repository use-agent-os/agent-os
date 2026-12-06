import { Check, CircleDashed, Hand, X, type LucideIcon } from 'lucide-react'
import type { HTMLAttributes } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webActivity'
import type { SubagentStatus } from '@/lib/session-panel/children'
import './status-glyph.css'

/**
 * One glyph per state, shared by the inbox and the session tree (web and
 * desktop), so "needs you" looks the same wherever it shows: working (a
 * breathing dot), needs you (a raised hand), done (a check), failed (a cross)
 * and idle (a dashed ring).
 */
export type ActivityState = 'working' | 'needs_you' | 'done' | 'failed' | 'idle'

export const ACTIVITY_STATES: readonly ActivityState[] = [
  'working',
  'needs_you',
  'done',
  'failed',
  'idle',
]

/** The icon of each state but working (a dot), for a badge drawn in another shape. */
export const ACTIVITY_ICONS: Record<Exclude<ActivityState, 'working'>, LucideIcon> = {
  needs_you: Hand,
  done: Check,
  failed: X,
  idle: CircleDashed,
}

export function activityStateLabel(state: ActivityState): string {
  switch (state) {
    case 'working':
      return t('webActivity.stateWorking')
    case 'needs_you':
      return t('webActivity.stateNeedsYou')
    case 'done':
      return t('webActivity.stateDone')
    case 'failed':
      return t('webActivity.stateFailed')
    default:
      return t('webActivity.stateIdle')
  }
}

/** A subagent's run status as one of the shared states. */
export function childActivityState(status: SubagentStatus): ActivityState {
  if (status === 'queued' || status === 'running') return 'working'
  if (status === 'done') return 'done'
  return 'failed'
}

/**
 * A session's state for the tree: waiting on the operator wins over running,
 * running over how a child ended; a session that is none of these is idle.
 */
export function sessionActivityState({
  needsYou,
  running,
  child,
}: {
  needsYou: boolean
  running: boolean
  child?: SubagentStatus | null
}): ActivityState {
  if (needsYou) return 'needs_you'
  if (running) return 'working'
  if (child) return childActivityState(child)
  return 'idle'
}

/**
 * The glyph. Decorative unless `label` is given (then it is an image with that
 * name); `title` shows the state in words on hover.
 */
export function StatusGlyph({
  state,
  size = 12,
  label,
  className,
  ...rest
}: {
  state: ActivityState
  size?: number
  label?: string
  className?: string
} & Omit<HTMLAttributes<HTMLSpanElement>, 'children'>) {
  const Icon = state === 'working' ? null : ACTIVITY_ICONS[state]
  return (
    <span
      {...rest}
      className={className ? `status-glyph ${className}` : 'status-glyph'}
      data-state={state}
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
      style={{ ['--glyph-size' as string]: `${size}px` }}
    >
      {Icon ? (
        <Icon size={size} strokeWidth={2.5} aria-hidden />
      ) : (
        <span className="status-glyph__dot" />
      )}
    </span>
  )
}
