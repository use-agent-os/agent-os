import { useCallback, useRef, useState } from 'react'
import type { WorkChange } from '@/lib/protocol/work_change.generated'
import { movedOn } from './review-logic'
import { useTicketWaits } from './use-review'

// Which decisions the review of a change offers, and what an open dialog is about. A
// dialog belongs to the version it was opened for and to no other.

export type Decision = 'approve' | 'revise' | 'discard'

/** An open dialog. */
export interface Deciding {
  what: Decision
  /** The version this was opened for, as it was then. */
  about: WorkChange
  /** Files whose lines were never in view. */
  unseen: number
  /** It is not up for this decision any more, whatever comes after. */
  over: boolean
}

/** *change*, *newer*: the version on the page and another one, as `useReview` gives them. */
export function useDeciding(ticketId: string, change: WorkChange | null, newer: WorkChange | null) {
  // The last version of the ticket, and nothing of it waits: what replaced it, or its
  // own run, may have come to nothing. Then the ticket waits and it can be asked again.
  const closed = !!change && !newer && ['failed', 'superseded'].includes(change.state)
  const waits = useTicketWaits(ticketId, closed)
  const ready = !!change && !newer && change.state === 'ready'

  const [deciding, setDeciding] = useState<Deciding | null>(null)
  if (deciding && !deciding.over) {
    const waiting = ready || (deciding.what === 'revise' && waits)
    if (!waiting || movedOn(deciding.about, change)) setDeciding({ ...deciding, over: true })
  }

  const version = `${change?.attempt}:${change?.commit}`
  /** The files of which lines were in view, each with its version. */
  const seen = useRef(new Set<string>())
  const onSeen = useCallback(
    (path: string) => void seen.current.add(`${version}:${path}`),
    [version],
  )
  return {
    /** It waits for a decision. */
    ready,
    /** It does not, but its ticket does: another version can be asked for. */
    waits,
    /** Names the version on the page. */
    version,
    /** Lines of the file at this path were in view. */
    onSeen,
    deciding,
    openDialog: (what: Decision) => {
      if (!change) return
      const unseen = change.files.filter((file) => !seen.current.has(`${version}:${file.path}`))
      setDeciding({ what, about: change, unseen: unseen.length, over: false })
    },
    closeDialog: () => setDeciding(null),
  }
}
