import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t as tShared } from '@/i18n'
import '@/i18n/en/webGithub'
import { errorCode, isSecondClick } from '@/lib/github/logic'
import { useOwnerProof } from '@/lib/github/owner-proof'
import { stopEffect } from '@/lib/github/tickets'
import { useSlow } from '@/lib/github/use-slow'
import { WORK_KEYS } from '@/lib/github/use-work'
import type { WorkStopResult, WorkTicket } from '@/lib/protocol/work.generated'
import { useConnection } from '@/stores/connection'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { Alert } from './Alert'
import { LockedHelp, ReconnectButton } from './owner'

// Stopping a ticket: what it does is said first, by the stage the ticket is in
// now. The gateway takes it only from a connection that proved it is the owner's.

/** Why the gateway took this connection for somebody else's, when it said so. */
function refusedVia(error: unknown): string | undefined {
  const via = (error as { details?: { via?: unknown } } | null)?.details?.via
  return typeof via === 'string' ? via : undefined
}

export function StopDialog({
  ticket,
  thread,
  checking,
  onClose,
}: {
  /** As it is now: the page follows it while the dialog is open. */
  ticket: WorkTicket
  thread: string
  /** Connected again, and it is not known yet whether to the ticket's gateway. */
  checking: boolean
  onClose: () => void
}) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  // The connection as it is, without the page's patience: nothing is sent into the void.
  const connected = useConnection((s) => s.state === 'connected')
  const ready = connected && !checking
  const { unproved, busy: commandRan, refuse } = useOwnerProof()
  const [sending, setSending] = useState(false)
  // A lost network can take minutes to show, and the whole app is behind the dialog.
  const slow = useSlow(sending)
  const locked = sending && !slow
  const [refused, setRefused] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)

  // The dialog can be closed and the page left while a stop is on its way: how it
  // ended is then told as a message, not lost.
  const gone = useRef(false)
  useEffect(() => {
    gone.current = false
    return () => {
      gone.current = true
    }
  }, [])

  const ended = ticket.endedAt != null && !sending
  const canStop = !ended && !unproved

  const stop = async (event: { detail: number }) => {
    if (sending || !ready || isSecondClick(event)) return
    setSending(true)
    setFailure(null)
    // On its own it has to say which ticket: several can be on their way.
    const tell = (message: string) => toast.error(`${thread}: ${message}`)
    const fail = (message: string) => (gone.current ? tell(message) : setFailure(message))
    try {
      const result = await rpc.call<WorkStopResult>('work.stop', { ticketId: ticket.ticketId })
      if (result.stopped) toast.success(tShared('webGithub.stopDone', { thread }))
      else toast.info(tShared('webGithub.stopAlready', { thread }))
      if (!gone.current) onClose()
    } catch (error) {
      const code = errorCode(error)
      if (code === 'work.operator_required') {
        if (gone.current) tell(`${t('github.locked.title')}. ${t('github.locked.nothing')}`)
        setRefused(true)
        refuse(refusedVia(error))
      } else if (code === 'work.not_found') fail(tShared('webGithub.stopGone'))
      else {
        const message = error instanceof Error ? error.message : String(error)
        fail(tShared('webGithub.stopFailed', { message }))
      }
    } finally {
      setSending(false)
      void queryClient.invalidateQueries({ queryKey: WORK_KEYS.tickets })
    }
  }

  let title
  let body
  if (ended) {
    title = tShared('webGithub.stopEndedTitle')
    body = <p>{tShared('webGithub.stopEndedBody')}</p>
  } else if (commandRan) {
    title = t('github.busy.title')
    body = <p>{t('github.busy.body')}</p>
  } else if (unproved) {
    title = t('github.locked.title')
    body = <LockedHelp to="stop" onLeave={onClose} />
  } else {
    title = tShared('webGithub.stopTitle', { thread })
    const effect = stopEffect(ticket)
    body = (
      <>
        {effect ? <p>{effect}</p> : null}
        <p>{tShared('webGithub.stopFinal')}</p>
        <p>{tShared('webGithub.stopForget')}</p>
      </>
    )
  }

  return (
    <Alert
      title={title}
      locked={locked}
      onClose={onClose}
      body={
        <>
          {refused && !ended ? <p>{t('github.locked.nothing')}</p> : null}
          {body}
        </>
      }
      actions={
        <>
          {/* First, so the dialog opens on it: Return must not stop anything. */}
          <Button
            aria-disabled={locked || undefined}
            onClick={() => (locked ? undefined : onClose())}
          >
            {canStop && !slow ? tShared('webGithub.stopCancel') : tShared('webGithub.stopClose')}
          </Button>
          {canStop ? (
            <Button
              variant="danger"
              aria-disabled={sending || !ready || undefined}
              onClick={(event) => void stop(event)}
            >
              {sending ? tShared('webGithub.stopWorking') : tShared('webGithub.stopConfirm')}
            </Button>
          ) : !ended && commandRan ? (
            <ReconnectButton onPress={onClose} />
          ) : null}
        </>
      }
    >
      {failure && canStop ? (
        <p role="alert" className="ghv-alert__failure">
          {failure}
        </p>
      ) : null}
      {slow ? (
        <p role="status" className="ghv-alert__failure">
          {tShared('webGithub.stopSlow')}
        </p>
      ) : canStop && !ready ? (
        <p role="status" className="ghv-alert__failure">
          {t(connected ? 'github.stop.checking' : 'github.stop.offline')}
        </p>
      ) : null}
    </Alert>
  )
}
