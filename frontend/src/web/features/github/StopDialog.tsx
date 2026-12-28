import { useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import '@/i18n/en/webSetup'
import { unlockState, useOperatorStanding } from '@/lib/operator-standing'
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
import { errorCode } from './logic'
import { WORK_KEYS } from './use-work'

// Stopping a ticket: what it does is said first, by the stage the ticket is in
// now. The gateway takes it only from a connection that proved it is the
// owner's, and says in its hello whether this one did.

const UNLOCK_COMMAND = 'agentos console --unlock'

/** What the gateway does with a ticket in this stage. */
function effect(stage: string): string | null {
  switch (stage) {
    case 'queued':
      return t('webGithub.stopQueued')
    case 'running':
      return t('webGithub.stopRunning')
    case 'replying':
      return t('webGithub.stopReplying')
    case 'answered':
      return t('webGithub.stopAnswered')
    case 'needs_you':
      return t('webGithub.stopNeedsYou')
    default:
      return null
  }
}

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
  const standing = unlockState(useOperatorStanding())
  const [busy, setBusy] = useState(false)
  const [refused, setRefused] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)

  const unproved = refused || (standing !== 'proved' && standing !== 'unknown')
  const ended = ticket.endedAt != null && !busy

  const stop = async () => {
    if (busy) return
    setBusy(true)
    setFailure(null)
    try {
      const result = await rpc.call<WorkStopResult>('work.stop', { ticketId: ticket.ticketId })
      if (result.stopped) toast.success(t('webGithub.stopDone', { thread }))
      else toast.info(t('webGithub.stopAlready', { thread }))
      onClose()
    } catch (error) {
      const code = errorCode(error)
      if (code === 'work.operator_required') setRefused(true)
      else if (code === 'work.not_found') setFailure(t('webGithub.stopGone'))
      else {
        const message = error instanceof Error ? error.message : String(error)
        setFailure(t('webGithub.stopFailed', { message }))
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
  } else if (unproved && standing === 'busy') {
    // Unlocked or not, the gateway trusts no browser until the command ends.
    title = t('webSetup.unlockBusyTitle')
    body = [t('webSetup.unlockBusyBody')]
  } else if (unproved) {
    title = t('webGithub.stopRefusedTitle')
    body = [t('webGithub.stopRefusedBody'), t('webGithub.stopRefusedHow')]
  } else {
    title = t('webGithub.stopTitle', { thread })
    body = [effect(ticket.stage), t('webGithub.stopFinal'), t('webGithub.stopForget')].filter(
      (line) => line !== null,
    )
  }

  return (
    <AlertDialog open onOpenChange={(open) => (open || busy ? undefined : onClose())}>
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
              {unproved && standing !== 'busy' && !ended ? (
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
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>
            {ended || unproved ? t('webGithub.stopClose') : t('webGithub.stopCancel')}
          </AlertDialogCancel>
          {ended || (unproved && standing === 'busy') ? null : unproved ? (
            <Button variant="primary" onClick={onUnlock}>
              {t('webGithub.stopUnlock')}
            </Button>
          ) : (
            <Button variant="danger" aria-disabled={busy || undefined} onClick={() => void stop()}>
              {busy ? t('webGithub.stopWorking') : t('webGithub.stopConfirm')}
            </Button>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
