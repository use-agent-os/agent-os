import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import '@/i18n/en/webSetup'
import { errorCode, isSecondClick } from '@/lib/github/logic'
import { useOwnerProof } from '@/lib/github/owner-proof'
import { stopEffect } from '@/lib/github/tickets'
import { useSlow } from '@/lib/github/use-slow'
import { WORK_KEYS } from '@/lib/github/use-work'
import type { WorkStopResult, WorkTicket } from '@/lib/protocol/work.generated'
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
import { UNLOCK_COMMAND } from './use-unlock'

// Stopping a ticket: what it does is said first, by the stage the ticket is in
// now. The gateway takes it only from a connection that proved it is the
// owner's, and says in its hello whether this one did.

export function StopDialog({
  ticket,
  thread,
  onClose,
  onUnlock,
  onCloseAutoFocus,
}: {
  /** As it is now: the page follows it while the dialog is open. */
  ticket: WorkTicket
  thread: string
  onClose: () => void
  onUnlock: () => void
  onCloseAutoFocus: (event: Event) => void
}) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const { unproved, busy: commandRuns, refuse } = useOwnerProof()
  const [busy, setBusy] = useState(false)
  const slow = useSlow(busy)
  const [failure, setFailure] = useState<string | null>(null)
  // Closed or left while a stop was on its way: how it ended is told as a message.
  const gone = useRef(false)
  useEffect(() => {
    gone.current = false
    return () => {
      gone.current = true
    }
  }, [])

  const ended = ticket.endedAt != null && !busy

  const stop = async (event: { detail: number }) => {
    if (busy || isSecondClick(event)) return
    setBusy(true)
    setFailure(null)
    // On its own it has to say which ticket: several can be on their way.
    const tell = (message: string) => toast.error(`${thread}: ${message}`)
    const fail = (message: string) => (gone.current ? tell(message) : setFailure(message))
    try {
      const result = await rpc.call<WorkStopResult>('work.stop', { ticketId: ticket.ticketId })
      if (result.stopped) toast.success(t('webGithub.stopDone', { thread }))
      else toast.info(t('webGithub.stopAlready', { thread }))
      if (!gone.current) onClose()
    } catch (error) {
      const code = errorCode(error)
      if (code === 'work.operator_required') {
        if (gone.current) tell(t('webGithub.stopRefusedTitle'))
        refuse()
      } else if (code === 'work.not_found') fail(t('webGithub.stopGone'))
      else {
        const message = error instanceof Error ? error.message : String(error)
        fail(t('webGithub.stopFailed', { message }))
      }
    } finally {
      setBusy(false)
      void queryClient.invalidateQueries({ queryKey: WORK_KEYS.tickets })
    }
  }

  let title: string
  let body: string[]
  if (ended) {
    title = t('webGithub.stopEndedTitle')
    body = [t('webGithub.stopEndedBody')]
  } else if (commandRuns) {
    // Unlocked or not, the gateway trusts no browser until the command ends.
    title = t('webSetup.unlockBusyTitle')
    body = [t('webSetup.unlockBusyBody')]
  } else if (unproved) {
    title = t('webGithub.stopRefusedTitle')
    body = [t('webGithub.stopRefusedBody'), t('webGithub.stopRefusedHow')]
  } else {
    title = t('webGithub.stopTitle', { thread })
    body = [stopEffect(ticket), t('webGithub.stopFinal'), t('webGithub.stopForget')].filter(
      (line) => line !== null,
    )
  }

  return (
    <AlertDialog open onOpenChange={(open) => (open || (busy && !slow) ? undefined : onClose())}>
      {/* Scrolls on a low window (400% zoom): which ticket it is and what the stop
          does must be readable before it is confirmed. */}
      <AlertDialogContent
        onCloseAutoFocus={onCloseAutoFocus}
        data-stop-dialog
        className="max-h-[calc(100dvh-2rem)] overflow-y-auto"
      >
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription asChild>
            <div className="flex flex-col gap-2">
              {body.map((line) => (
                <p key={line}>{line}</p>
              ))}
              {unproved && !commandRuns && !ended ? (
                <code className="gh-command">{UNLOCK_COMMAND}</code>
              ) : null}
            </div>
          </AlertDialogDescription>
        </AlertDialogHeader>
        {failure ? (
          <p role="alert" className="text-danger">
            {failure}
          </p>
        ) : null}
        {slow ? <p role="status">{t('webGithub.stopSlow')}</p> : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy && !slow}>
            {ended || unproved || slow ? t('webGithub.stopClose') : t('webGithub.stopCancel')}
          </AlertDialogCancel>
          {ended || commandRuns ? null : unproved ? (
            <Button variant="primary" onClick={onUnlock}>
              {t('webGithub.stopUnlock')}
            </Button>
          ) : (
            <Button
              variant="danger"
              aria-disabled={busy || undefined}
              onClick={(event) => void stop(event)}
            >
              {busy ? t('webGithub.stopWorking') : t('webGithub.stopConfirm')}
            </Button>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
