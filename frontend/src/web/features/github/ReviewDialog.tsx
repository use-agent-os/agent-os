import { useQueryClient } from '@tanstack/react-query'
import { TriangleAlert } from 'lucide-react'
import { useId, useRef, useState, type ReactNode } from 'react'
import { useRpc } from '@/app/providers'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import '@/i18n/en/webSetup'
import type {
  WorkChange,
  WorkChangeApproveResult,
  WorkChangeDiscardResult,
  WorkChangeReviseResult,
} from '@/lib/protocol/work_change.generated'
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/web/components/ui/alert-dialog'
import { Button } from '@/web/components/ui/button'
import { Textarea } from '@/web/components/ui/input'
import { Shown, spelled } from './marks'
import { checkWarning, refusalOf, type Refusal } from './review-logic'
import { noteDecided } from './use-review'
import { UNLOCK_COMMAND, useOwnerProof } from './use-unlock'
import { WORK_KEYS } from './use-work'
import { publicText } from './words'

// The three decisions on a change, each asked once more before it is sent. What is
// sent names the version that was read: its run, and for an approval its commit and
// its digest. The gateway takes a decision only from a connection that proved it is
// the owner's, and only while the version is what was read.

export type Decision = 'approve' | 'revise' | 'discard'

/** What the gateway takes at most, counted as it counts. */
export const MAX_NOTE = 4_000
const lengthOf = (note: string) => [...note].length

/** Where an approval sends the commit, and which one. */
function Target({ change }: { change: WorkChange }) {
  const { head, pull } = change
  const code = (text: string | null | undefined) => (
    <code>
      <Shown name>{text ?? ''}</Shown>
    </code>
  )
  const facts: [string, ReactNode][] = [
    [t('webGithub.factRepository'), spelled(change.repo)],
    [t('webGithub.factInto'), code(change.baseBranch)],
    [t('webGithub.factBranch'), code(head && `${head.owner}:${head.branch}`)],
    [t('webGithub.factCommit'), code(change.commit)],
    [t('webGithub.factPull'), pull ? `#${pull.number}` : t('webGithub.pullNew')],
  ]
  return (
    <dl className="gr-target">
      {facts.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>
            <bdi>{value}</bdi>
          </dd>
        </div>
      ))}
    </dl>
  )
}

export function DecideDialog({
  decision,
  change,
  over,
  unopened,
  note,
  onNote,
  onClose,
  onUnlock,
  onCloseAutoFocus,
}: {
  decision: Decision
  /** The version that is on the page. */
  change: WorkChange
  /** It is not up for this decision any more: the page heard so while this was open. */
  over: boolean
  /** Files whose lines were never on the page. */
  unopened: number
  /** The owner's words so far. The page keeps them while this is closed. */
  note: string
  onNote: (note: string) => void
  onClose: () => void
  onUnlock: () => void
  onCloseAutoFocus: (event: Event) => void
}) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const { unproved, busy: commandRuns, refuse } = useOwnerProof()
  const [busy, setBusy] = useState(false)
  const [refusal, setRefusal] = useState<Refusal | null>(null)
  const field = useRef<HTMLTextAreaElement>(null)
  const ids = { note: useId(), count: useId() }

  const { ticketId, attempt } = change
  const length = lengthOf(note)
  const tooLong = decision === 'revise' && length > MAX_NOTE
  const empty = decision === 'revise' && !note.trim()
  const ended = !busy && (over || refusal?.over === true)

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
      onNote('')
      // The answer does not carry the change. A version that waited is void at once.
      if (change.state === 'ready') {
        noteDecided(queryClient, { ...change, state: 'superseded', approvalDigest: null })
      }
    }
  }

  const decide = async () => {
    if (busy || empty || tooLong) return
    setBusy(true)
    setRefusal(null)
    try {
      await send()
      onClose()
    } catch (error) {
      const refused = refusalOf(error)
      if (refused.unproved) refuse(refused.unproved.via)
      else setRefusal(refused)
      // Why changes are held is read with the state of GitHub work.
      void queryClient.invalidateQueries({ queryKey: WORK_KEYS.source })
    } finally {
      setBusy(false)
      void queryClient.invalidateQueries({ queryKey: WORK_KEYS.changes })
      void queryClient.invalidateQueries({ queryKey: WORK_KEYS.tickets })
    }
  }

  let title: string
  let body: ReactNode
  let actions: ReactNode = null
  let leave = t('webGithub.stopClose')
  if (ended) {
    title = t('webGithub.overTitle')
    body = refusal ? null : <p>{t('webGithub.overBody')}</p>
  } else if (commandRuns) {
    title = t('webSetup.unlockBusyTitle')
    body = <p>{t('webSetup.unlockBusyBody')}</p>
  } else if (unproved) {
    title = t('webGithub.unlockTitle')
    body = (
      <>
        <p>
          {t('webGithub.unlockBody')} {t('webGithub.unlockNothing')}
        </p>
        <p>{t('webGithub.unlockHow')}</p>
        <code className="gh-command">{UNLOCK_COMMAND}</code>
      </>
    )
    actions = (
      <Button variant="primary" onClick={onUnlock}>
        {t('webGithub.stopUnlock')}
      </Button>
    )
  } else if (decision === 'approve') {
    const warning = checkWarning(change.checks)
    title = change.pull
      ? t('webGithub.approveTitleUpdate', { pull: String(change.pull.number) })
      : t('webGithub.approveTitleNew')
    body = (
      <>
        {warning ? (
          <p className="gr-warning">
            <TriangleAlert aria-hidden />
            <span>{warning}</span>
          </p>
        ) : null}
        <Target change={change} />
        <p>
          {t('webGithub.approveBody')} {t('webGithub.approveFinal')}
        </p>
        {unopened ? <p>{tPlural('webGithub.confirmUnopened', unopened)}</p> : null}
      </>
    )
    leave = t('webGithub.approveCancel')
    actions = (
      <Button variant="primary" aria-disabled={busy || undefined} onClick={() => void decide()}>
        {busy ? t('webGithub.approveWorking') : t('webGithub.approveConfirm')}
      </Button>
    )
  } else if (decision === 'discard') {
    title = t('webGithub.discardTitle')
    body = (
      <>
        <p>{t('webGithub.discardBody')}</p>
        <p>{publicText(change)}</p>
      </>
    )
    leave = t('webGithub.discardCancel')
    actions = (
      <Button variant="danger" aria-disabled={busy || undefined} onClick={() => void decide()}>
        {busy ? t('webGithub.discardWorking') : t('webGithub.discardConfirm')}
      </Button>
    )
  } else {
    title = t('webGithub.askTitle')
    body = (
      <>
        <p>{change.state === 'ready' ? t('webGithub.askBody') : t('webGithub.askBodyOver')}</p>
        <p>{publicText(change)}</p>
      </>
    )
    leave = t('webGithub.askCancel')
    actions = (
      <Button
        variant="primary"
        aria-disabled={busy || empty || tooLong || undefined}
        onClick={() => void decide()}
      >
        {busy ? t('webGithub.askWorking') : t('webGithub.askSend')}
      </Button>
    )
  }
  const asks = decision === 'revise' && !ended && !unproved

  return (
    <AlertDialog open onOpenChange={(open) => (open || busy ? undefined : onClose())}>
      {/* Scrolls on a low window: what is decided must be readable before it is confirmed. */}
      <AlertDialogContent
        onOpenAutoFocus={(event) => {
          if (!field.current) return
          event.preventDefault()
          field.current.focus()
        }}
        onCloseAutoFocus={onCloseAutoFocus}
        data-decision={decision}
        className="max-h-[calc(100dvh-2rem)] overflow-y-auto"
      >
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription asChild>
            <div className="flex flex-col gap-2">{body}</div>
          </AlertDialogDescription>
        </AlertDialogHeader>
        {asks ? (
          <div className="flex flex-col gap-1.5">
            <label htmlFor={ids.note} className="font-medium">
              {t('webGithub.askField')}
            </label>
            <Textarea
              id={ids.note}
              ref={field}
              rows={5}
              value={note}
              readOnly={busy}
              aria-invalid={tooLong || undefined}
              aria-describedby={tooLong ? ids.count : undefined}
              onChange={(event) => onNote(event.target.value)}
            />
            {tooLong ? (
              <p id={ids.count} role="alert" className="text-small text-danger">
                {t('webGithub.askTooLong', { max: MAX_NOTE, count: length })}
              </p>
            ) : null}
          </div>
        ) : null}
        {refusal && !unproved ? (
          <p role="alert" className="text-danger">
            {refusal.text}
          </p>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>{leave}</AlertDialogCancel>
          {actions}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
