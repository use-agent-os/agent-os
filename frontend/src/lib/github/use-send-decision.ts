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
import { useSlow } from './use-slow'
import { WORK_KEYS } from './use-work'
import type { FixText } from './words'

// The three decisions on a change, each asked once more in a dialog before it is sent.
// What is sent names the version the dialog was opened for, its run, and for an approval
// its commit and its digest. The gateway takes a decision only from a connection that
// proved it is the owner's, and only while the version is what was read.

/** What the gateway takes at most, counted as it counts. */
export const MAX_NOTE = 4_000
const lengthOf = (note: string) => [...note].length

/**
 * What an app does before an approval goes out, such as asking for a fingerprint or
 * signing it: answers what is sent in place of *terms*. Until it has answered nothing was
 * sent, so what it throws says in full why, for the owner to read. *wanted*: whether the
 * approval is still waited for; once it is not, nobody has to be asked.
 */
export type Confirm = (
  method: 'work.change.approve',
  terms: Record<string, unknown>,
  wanted: () => boolean,
) => Promise<Record<string, unknown>>

/** Its message says why nothing was sent, and nothing is. */
class NotSent extends Error {}

/** What the dialog for one decision knows and does; the dialog itself only draws it. */
export function useSendDecision({
  decision,
  change,
  thread,
  over,
  held,
  connected,
  note,
  onNote,
  onClose,
  confirm,
}: {
  decision: Decision
  /** The version the dialog was opened for, as it was then. */
  change: WorkChange
  /** Names the ticket in a message that stands on its own. */
  thread: string
  /** It is not up for this decision any more: the page heard so while this was open. */
  over: boolean
  /** Why nothing can be started now. */
  held: FixText | null
  connected: boolean
  /** The owner's words so far. The page keeps them while this is closed. */
  note: string
  onNote: Dispatch<SetStateAction<string>>
  onClose: () => void
  confirm?: Confirm
}) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const proof = useOwnerProof()
  const [busy, setBusy] = useState(false)
  /** Busy, and nothing was sent yet: the owner is asked for more than a click. */
  const [asking, setAsking] = useState(false)
  // Patience is for an answer of the gateway, not for one of the owner.
  const slow = useSlow(busy && !asking)
  const [refusal, setRefusal] = useState<Refusal | null>(null)
  // A try that ended without an answer may have gone through. No later one takes that
  // back, so from then on nothing here says that nothing was decided or sent.
  const [unsure, setUnsure] = useState(false)
  /** Closed while its request was on the way, by hand or with the page around it. */
  const left = useRef<false | 'by hand' | 'taken away'>(false)
  // Without the proof nothing more is sent. What is on its way may still go through, so
  // until its answer nobody is told that nothing was decided.
  const unproved = proof.unproved && !busy

  const { ticketId, attempt } = change
  const length = lengthOf(note)
  const tooLong = decision === 'revise' && length > MAX_NOTE
  const empty = decision === 'revise' && !note.trim()
  const ended = !busy && (over || refusal?.over === true)
  let hindrance: string | null = null
  if (!connected) hindrance = t('webGithub.decideOffline')
  else if (held && decision !== 'discard') {
    hindrance = unsure
      ? `${t('webGithub.decideHeldShort', { why: held.title })} ${held.fix}`
      : t('webGithub.decideHeld', { why: held.title, fix: held.fix })
  }
  const stopped = busy ? null : hindrance

  /** Whether it can go out as things are now, for one that waited for the owner. */
  const open = useRef(true)
  useEffect(() => {
    open.current = !over && !hindrance && !proof.unproved
  })

  // Taken off the screen is left as well: a link or a notification leads away at any
  // time, and what came of the request must still be told.
  useEffect(() => {
    left.current = false
    return () => {
      left.current ||= 'taken away'
    }
  }, [])
  const leave = () => {
    left.current = 'by hand'
    onClose()
  }

  const ask = async (confirm: Confirm, terms: Record<string, unknown>) => {
    const wanted = () => !left.current && open.current
    setAsking(true)
    try {
      const sent = await confirm('work.change.approve', terms, wanted)
      if (wanted()) return sent
    } catch (error) {
      // Why it is not wanted any more says more than what came of asking.
      if (wanted()) throw new NotSent(error instanceof Error ? error.message : String(error))
    } finally {
      setAsking(false)
    }
    throw new NotSent(t('webGithub.decideNotSent'))
  }

  const send = async () => {
    if (decision === 'approve') {
      const { commit, approvalDigest } = change
      const terms = { ticketId, attempt, commit, approvalDigest }
      const sent = confirm ? await ask(confirm, terms) : terms
      const answer = await rpc.call<WorkChangeApproveResult>('work.change.approve', sent)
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
    setRefusal(null)
    try {
      await send()
      if (!left.current) onClose()
    } catch (error) {
      // On its own it has to say which ticket: the page may be about another one by now.
      const tell = (message: string) => toast.error(`${thread}: ${message}`)
      const notSent = error instanceof NotSent
      const said: Refusal = notSent ? { text: error.message } : refusalOf(error)
      // This one was not taken, which says nothing about the one before it.
      const refused = unsure && !said.unsure ? { ...said, text: t('webGithub.decideUnsure') } : said
      if (refused.unsure) setUnsure(true)
      if (left.current) {
        // Closed by hand before anything was sent, that is what was wanted.
        if (!notSent || left.current === 'taken away')
          tell(refused.text || t('webGithub.decideUnproved'))
      } else {
        if (refused.unproved) proof.refuse(refused.unproved.via)
        if (refused.text) setRefusal(refused)
      }
      if (notSent) return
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
    commandRuns: proof.busy && !busy,
    /**
     * It was confirmed, and there is no answer yet. *asking*: the owner is asked first and
     * nothing was sent. *slow*: it takes so long that the dialog can be left.
     */
    busy,
    asking,
    slow,
    /** What came of the last try. */
    refusal,
    /** One of the tries may have gone through all the same. */
    unsure,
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
