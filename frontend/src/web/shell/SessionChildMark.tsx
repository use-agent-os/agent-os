// What a nested (subagent) row of the session list adds to a plain row: the
// child's own avatar with its status badge, and the status in words. Loaded
// on demand, the first time a parent is opened: the avatar generator stays
// out of the console's first load.
import { Ban, Clock3 } from 'lucide-react'
import { childFromSessionRow, type SubagentStatus } from '@/lib/session-panel/children'
import { ACTIVITY_ICONS } from '@/views/activity/StatusGlyph'
import { noteLabel, statusLabel } from '@/web/features/chat/panels/session/SubagentRow'
import { SubagentAvatar } from '@/web/features/chat/panels/session/SubagentAvatar'
import '@/web/styles/session-panel.css'
import type { SessionRow } from './session-list'

// Done and failed are the shared state glyphs' (views/activity/StatusGlyph.tsx).
const Done = ACTIVITY_ICONS.done
const Failed = ACTIVITY_ICONS.failed

function BadgeIcon({ status }: { status: SubagentStatus }) {
  if (status === 'queued') return <Clock3 />
  if (status === 'done') return <Done />
  if (status === 'failed') return <Failed />
  if (status === 'cancelled') return <Ban />
  return null
}

/** The avatar the Session tab draws for this child, with the same badge. Decorative. */
export function ChildAvatar({ row }: { row: SessionRow }) {
  const { status } = childFromSessionRow(row)
  return (
    <span className="ws-subagent-avatar session-child-avatar" data-status={status} aria-hidden>
      <SubagentAvatar seed={row.key} badged />
      <span className="ws-subagent-badge motion-status" data-status={status}>
        {status === 'running' ? (
          <span className="ws-subagent-core" />
        ) : (
          <BadgeIcon status={status} />
        )}
      </span>
    </span>
  )
}

/** The child's state in words, as the Session tab says it, and its own progress note. */
export function ChildStatus({ row }: { row: SessionRow }) {
  const child = childFromSessionRow(row)
  const note = child.statusNote ? noteLabel(child.statusNote) : null
  return (
    <span data-child-status title={note ?? undefined}>
      {statusLabel(child)}
      {note ? (
        <>
          <span aria-hidden>{' · '}</span>
          <span data-child-note data-phase={child.statusNote?.phase}>
            {note}
          </span>
        </>
      ) : null}
      <span aria-hidden>{' · '}</span>
    </span>
  )
}
