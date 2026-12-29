import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import type {
  WorkChange,
  WorkChangeApproveResult,
  WorkChangeDiscardResult,
  WorkChangeReviseResult,
} from '@/lib/protocol/work_change.generated'
import { isSecondClick } from './logic'
import { useOwnerProof } from './owner-proof'
import { refusalOf, type Refusal } from './review-logic'
import type { Decision } from './use-deciding'
import { noteDecided } from './use-review'
import { WORK_KEYS } from './use-work'
import type { FixText } from './words'

// The three decisions on a change, each asked once more in a dialog before it is sent.
// What is sent names the version the dialog was opened for, its run, and for an approval
// its commit and its digest. The gateway takes a decision only from a connection that
// proved it is the owner's, and only while the version is what was read.

/** What the gateway takes at most, counted as it counts. */
export const MAX_NOTE = 4_000
const lengthOf = (note: string) => [...note].length

/** After this long without an answer the dialog can be left. */
const PATIENCE_MS = 10_000

/** What the dialog for one decision knows and does; the dialog itself only draws it. */
export function useSendDecision({
  decision,
  change,
  over,
  held,
  connected,
  note,
  onNote,
  onClose,
}: {
  decision: Decision
  /** The version the dialog was opened for, as it was then. */
  change: WorkChange
  /** It is not up for this decision any more: the page heard so while this was open. */
  over: boolean
  /** Why nothing can be started now. */
  held: FixText | null
  connected: boolean
  /** The owner's words so far. The page keeps them while this is closed. */
  note: string
  onNote: Dispatch<SetStateAction<string>>
  onClose: () => void
}) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const { unproved, busy: commandRuns, refuse } = useOwnerProof()
  const [busy, setBusy] = useState(false)
  const [slow, setSlow] = useState(false)
  const [refusal, setRefusal] = useState<Refusal | null>(null)
  /** Closed while its request was on the way. */
  const left = useRef(false)

  const { ticketId, attempt } = change
  const length = lengthOf(note)
  const tooLong = decision === 'revise' && length > MAX_NOTE
  const empty = decision === 'revise' && !note.trim()
  const ended = !busy && (over || refusal?.over === true)
  let stopped: string | null = null
  if (!busy && !connected) stopped = t('webGithub.decideOffline')
  else if (!busy && held && decision !== 'discard') {
    stopped = t('webGithub.decideHeld', { why: held.title, fix: held.fix })
  }

  useEffect(() => {
    if (!busy) return
    const timer = window.setTimeout(() => setSlow(true), PATIENCE_MS)
    return () => window.clearTimeout(timer)
  }, [busy])
  // Taken off the screen is left as well: a link or a notification leads away at any
  // time, and what came of the request must still be told.
  useEffect(() => {
    left.current = false
    return () => {
      left.current = true
    }
  }, [])
  const leave = () => {
    left.current = true
    onClose()
  }

  const send = async () => {
    if (decision === 'approve') {
      const { commit, approvalDigest } = change
      const terms = { ticketId, attempt, commit, approvalDigest }
      const answer = await rpc.call<WorkChangeApproveResult>('work.change.approve', terms)
      noteDecided(queryClient, answer.change)
    } else if (decision === 'discard') {
      const which = { ticketId, attempt }
      const answer = await rpc.call<WorkChangeDiscardResult>('work.change.discard', which)
      noteDecided(queryClient, answer.change)
    } else {
      await rpc.call<WorkChangeReviseResult>('work.change.revise', { ticketId, attempt, note })
      // Not what was typed since in another dialog, when this one was left.
      onNote((now) => (now === note ? '' : now))
      // The answer does not carry the change. A version that waited is void at once.
      if (change.state === 'ready') {
        noteDecided(queryClient, { ...change, state: 'superseded', approvalDigest: null })
      }
    }
  }

  const decide = async (event: { detail: number }) => {
    if (busy || ended || unproved || stopped || empty || tooLong || isSecondClick(event)) return
    setBusy(true)
    setSlow(false)
    setRefusal(null)
    try {
      await send()
      if (!left.current) onClose()
    } catch (error) {
      const refused = refusalOf(error)
      if (left.current) toast.error(refused.text || t('webGithub.unlockTitle'))
      else if (refused.unproved) refuse(refused.unproved.via)
      else setRefusal(refused)
      // Why changes are held is read with the state of GitHub work.
      void queryClient.invalidateQueries({ queryKey: WORK_KEYS.source })
    } finally {
      setBusy(false)
      void queryClient.invalidateQueries({ queryKey: WORK_KEYS.changes })
      void queryClient.invalidateQueries({ queryKey: WORK_KEYS.tickets })
    }
  }

  return {
    /** This connection may not decide; *commandRuns*: until an agent command ends. */
    unproved,
    commandRuns,
    /** The request is on the way; *slow*: for so long that the dialog can be left. */
    busy,
    slow,
    refusal,
    /** Nothing of it can be sent any more. */
    ended,
    /** Why it cannot be sent now, though the version is still the one. */
    stopped,
    /** Of the owner's words: how long they are, and whether they can be sent. */
    length,
    tooLong,
    empty,
    /** Confirmed by *event*. The second click of a double click confirms nothing. */
    decide,
    leave,
  }
}
