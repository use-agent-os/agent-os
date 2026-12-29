import { useQueryClient } from '@tanstack/react-query'
import { TriangleAlert } from 'lucide-react'
import {
  useEffect,
  useId,
  useRef,
  useState,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
} from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import '@/i18n/en/webSetup'
import { isSecondClick } from '@/lib/github/logic'
import { checkWarning, refusalOf, type Refusal } from '@/lib/github/review-logic'
import { noteDecided } from '@/lib/github/use-review'
import { WORK_KEYS } from '@/lib/github/use-work'
import { flagText, publicText, type FixText } from '@/lib/github/words'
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
import { UNLOCK_COMMAND, useOwnerProof } from './use-unlock'

// The three decisions on a change, each asked once more before it is sent. A dialog
// belongs to the version it was opened for and to no other: what is sent names that
// one, its run, and for an approval its commit and its digest. The gateway takes a
// decision only from a connection that proved it is the owner's, and only while the
// version is what was read.

export type Decision = 'approve' | 'revise' | 'discard'

/** What the gateway takes at most, counted as it counts. */
export const MAX_NOTE = 4_000
const lengthOf = (note: string) => [...note].length

/** After this long without an answer the dialog can be left. */
const PATIENCE_MS = 10_000
/** As much of the digest as somebody compares by eye with the one a signature names. */
const DIGEST_SHOWN = 12
/** Files that are named in the confirmation; there can be a hundred. */
const NAMED = 5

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
    [t('webGithub.factDigest'), code(`${change.approvalDigest?.slice(0, DIGEST_SHOWN)}…`)],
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

/** The files that make something run by itself, by name: a closed one was easily missed. */
function Automation({ change }: { change: WorkChange }) {
  const files = change.files.filter((file) => file.flags.includes('automation'))
  if (!files.length) return null
  return (
    <div className="gr-warning" data-ov-tone="warn">
      <TriangleAlert aria-hidden />
      <div>
        <p>{flagText('automation')}:</p>
        <ul role="list">
          {files.slice(0, NAMED).map((file) => (
            <li key={file.path}>
              <code>
                <Shown name>{file.path}</Shown>
              </code>
            </li>
          ))}
          {files.length > NAMED ? (
            <li>{t('webGithub.confirmMore', { count: files.length - NAMED })}</li>
          ) : null}
        </ul>
      </div>
    </div>
  )
}

export function DecideDialog({
  decision,
  change,
  over,
  held,
  connected,
  unseen,
  note,
  onNote,
  onClose,
  onUnlock,
  onCloseAutoFocus,
}: {
  decision: Decision
  /** The version this was opened for, as it was then. */
  change: WorkChange
  /** It is not up for this decision any more: the page heard so while this was open. */
  over: boolean
  /** Why nothing can be started now. */
  held: FixText | null
  connected: boolean
  /** Files whose lines were never in view. */
  unseen: number
  /** The owner's words so far. The page keeps them while this is closed. */
  note: string
  onNote: Dispatch<SetStateAction<string>>
  onClose: () => void
  onUnlock: () => void
  onCloseAutoFocus: (event: Event) => void
}) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const { unproved, busy: commandRuns, refuse } = useOwnerProof()
  const [busy, setBusy] = useState(false)
  const [slow, setSlow] = useState(false)
  const [refusal, setRefusal] = useState<Refusal | null>(null)
  /** Closed while its request was on the way. */
  const left = useRef(false)
  const field = useRef<HTMLTextAreaElement>(null)
  const ids = { note: useId(), count: useId() }

  const { ticketId, attempt } = change
  const length = lengthOf(note)
  const tooLong = decision === 'revise' && length > MAX_NOTE
  const empty = decision === 'revise' && !note.trim()
  const ended = !busy && (over || refusal?.over === true)
  /** Why it cannot be sent now, though the version is still the one. */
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
    if (busy || stopped || empty || tooLong || isSecondClick(event)) return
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

  let title: string
  let body: ReactNode
  let actions: ReactNode = null
  let leaving = t('webGithub.stopClose')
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
    body = stopped ? null : (
      <>
        {warning ? (
          <p className="gr-warning">
            <TriangleAlert aria-hidden />
            <span>{warning}</span>
          </p>
        ) : null}
        <Automation change={change} />
        {unseen ? (
          <p className="gr-warning" data-ov-tone="warn">
            <TriangleAlert aria-hidden />
            <span>{tPlural('webGithub.confirmUnseen', unseen)}</span>
          </p>
        ) : null}
        <Target change={change} />
        <p>{t('webGithub.approveBody')}</p>
        <p>
          <strong className="gr-final">{t('webGithub.approveFinal')}</strong>{' '}
          {t('webGithub.approveFinalWhy')}
        </p>
      </>
    )
    leaving = t('webGithub.approveCancel')
    const confirm = warning ? t('webGithub.approveAnyway') : t('webGithub.approveConfirm')
    actions = (
      <Button
        variant="primary"
        aria-disabled={busy || undefined}
        onClick={(event) => void decide(event)}
      >
        {busy ? t('webGithub.approveWorking') : confirm}
      </Button>
    )
  } else if (decision === 'discard') {
    title = t('webGithub.discardTitle')
    body = stopped ? null : (
      <>
        <p>{t('webGithub.discardBody')}</p>
        <p>{publicText(change)}</p>
      </>
    )
    leaving = t('webGithub.discardCancel')
    actions = (
      <Button
        variant="danger"
        aria-disabled={busy || undefined}
        onClick={(event) => void decide(event)}
      >
        {busy ? t('webGithub.discardWorking') : t('webGithub.discardConfirm')}
      </Button>
    )
  } else {
    title = t('webGithub.askTitle')
    body = stopped ? null : (
      <>
        <p>
          {change.state === 'ready' ? t('webGithub.askBody') : t('webGithub.askBodyOver')}{' '}
          {publicText(change)}
        </p>
        <p>
          <strong className="gr-final">{t('webGithub.askPrivate')}</strong>
        </p>
      </>
    )
    leaving = t('webGithub.askCancel')
    actions = (
      <Button
        variant="primary"
        aria-disabled={busy || empty || tooLong || undefined}
        onClick={(event) => void decide(event)}
      >
        {busy ? t('webGithub.askWorking') : t('webGithub.askSend')}
      </Button>
    )
  }
  const asks = decision === 'revise' && !ended && !unproved
  const waits = stopped && !ended && !unproved
  if (waits) {
    leaving = t('webGithub.stopClose')
    actions = null
  }

  return (
    <AlertDialog open onOpenChange={(open) => (open || (busy && !slow) ? undefined : leave())}>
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
            <div className="flex flex-col gap-2">
              {body}
              {waits ? <p>{stopped}</p> : null}
            </div>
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
        {busy && slow ? <p role="status">{t('webGithub.decideSlow')}</p> : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy && !slow}>
            {busy && slow ? t('webGithub.stopClose') : leaving}
          </AlertDialogCancel>
          {actions}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
